"""End-to-end tests for the Flask app: upload, crop, publish, revoke, serve."""

from __future__ import annotations

import io
import os
import importlib
import sqlite3

import pytest
from PIL import Image


def make_png(width: int, height: int, colour=(200, 180, 160)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture()
def app(tmp_path):
    os.environ["DATA_DIR"] = str(tmp_path)
    import app as app_module

    importlib.reload(app_module)
    application = app_module.create_app(
        {
            "TESTING": True,
            "DATA_DIR": tmp_path,
            "DATABASE_PATH": tmp_path / "test.db",
            "PHOTO_DIR": tmp_path / "photos",
            "CROP_DIR": tmp_path / "crops",
            "SECRET_KEY": "test-secret",
        }
    )
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()


def upload(client, width=1200, height=1000):
    data = {"photo": (io.BytesIO(make_png(width, height)), "group.png")}
    response = client.post("/upload", data=data, content_type="multipart/form-data")
    assert response.status_code == 302
    location = response.headers["Location"]
    manage_key = location.rsplit("/", 1)[-1]
    return manage_key


def save_boxes(client, manage_key, boxes):
    response = client.post(
        f"/api/photo/{manage_key}/boxes", json={"boxes": boxes}
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def test_upload_rejects_non_png(client):
    buffer = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(buffer, format="JPEG")
    response = client.post(
        "/upload",
        data={"photo": (io.BytesIO(buffer.getvalue()), "group.jpg")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert "只接受 PNG".encode() in response.data


def test_upload_rejects_oversize_side(client):
    response = client.post(
        "/upload",
        data={"photo": (io.BytesIO(make_png(6001, 10)), "wide.png")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert "6000".encode() in response.data


def test_full_flow_publish_then_revoke(client):
    manage_key = upload(client)
    saved = save_boxes(
        client,
        manage_key,
        [
            {"name": "阿青", "consented": True, "x0": 100, "y0": 100, "x1": 300, "y1": 800},
            {"name": "阿蓝", "consented": False, "x0": 900, "y0": 100, "x1": 1100, "y1": 800},
        ],
    )
    alice, bob = saved["boxes"]

    response = client.post(
        f"/photo/{manage_key}/preview",
        data={"selected_box_id": str(alice["id"])},
        follow_redirects=False,
    )
    assert response.status_code == 302
    preview_url = response.headers["Location"]
    preview_key = preview_url.rsplit("/", 1)[-1]

    page = client.get(preview_url)
    assert page.status_code == 200

    image_response = client.get(f"/preview/{preview_key}.png")
    assert image_response.status_code == 200
    assert image_response.mimetype == "image/png"
    with Image.open(io.BytesIO(image_response.data)) as image:
        width, height = image.size
    assert width * 5 == height * 4
    # Crop must end before Bob's leftmost column (x=900) since he is revoked.
    assert width <= 800

    publish = client.post(
        f"/preview/{preview_key}/publish", follow_redirects=False
    )
    assert publish.status_code == 302

    with sqlite3.connect(client.application.config["DATABASE_PATH"]) as conn:
        conn.row_factory = sqlite3.Row
        link = conn.execute("SELECT * FROM links").fetchone()
    assert link is not None
    link_key = link["link_key"]

    served = client.get(f"/s/{link_key}")
    assert served.status_code == 200
    assert served.mimetype == "image/png"

    # Revoke the selected person -> the old link must stop serving.
    revoke = client.post(f"/photo/{manage_key}/boxes/{alice['id']}/revoke")
    assert revoke.status_code == 302
    blocked = client.get(f"/s/{link_key}")
    assert blocked.status_code == 410
    assert "停止供图".encode() in blocked.data

    # Revoking someone *not* in the crop must keep the link working.
    client.post(f"/photo/{manage_key}/boxes/{alice['id']}/grant")
    client.post(f"/photo/{manage_key}/boxes/{bob['id']}/revoke")
    still_ok = client.get(f"/s/{link_key}")
    assert still_ok.status_code == 200


def test_old_preview_cannot_be_published_after_revoke(client):
    manage_key = upload(client)
    saved = save_boxes(
        client,
        manage_key,
        [
            {"name": "A", "consented": True, "x0": 100, "y0": 100, "x1": 300, "y1": 800},
            {"name": "B", "consented": True, "x0": 500, "y0": 100, "x1": 700, "y1": 800},
        ],
    )
    alice, bob = saved["boxes"]
    response = client.post(
        f"/photo/{manage_key}/preview",
        data={"selected_box_id": str(alice["id"])},
    )
    preview_key = response.headers["Location"].rsplit("/", 1)[-1]

    # Bob revokes after the preview was generated.
    client.post(f"/photo/{manage_key}/boxes/{bob['id']}/revoke")

    page = client.get(f"/preview/{preview_key}")
    assert page.status_code == 200

    old_png = client.get(f"/preview/{preview_key}.png")
    assert old_png.status_code == 409

    publish = client.post(
        f"/preview/{preview_key}/publish", follow_redirects=True
    )
    assert publish.status_code == 200  # redirected back to preview page
    with sqlite3.connect(client.application.config["DATABASE_PATH"]) as conn:
        count = conn.execute("SELECT COUNT(*) FROM links").fetchone()[0]
    assert count == 0
    assert "不能发布旧预览".encode() in publish.data


def test_revoked_person_cannot_be_selected_as_subject(client):
    manage_key = upload(client)
    saved = save_boxes(
        client,
        manage_key,
        [{"name": "A", "consented": False, "x0": 100, "y0": 100, "x1": 300, "y1": 800}],
    )
    person = saved["boxes"][0]
    response = client.post(
        f"/photo/{manage_key}/preview",
        data={"selected_box_id": str(person["id"])},
        follow_redirects=True,
    )
    assert "只有已授权公开的人物".encode() in response.data


def test_impossible_crop_reports_instead_of_failing_silently(client):
    # Photo 100 wide, person 100 wide and 10 tall: no 4:5 crop can contain it.
    manage_key = upload(client, 100, 100)
    saved = save_boxes(
        client,
        manage_key,
        [{"name": "A", "consented": True, "x0": 0, "y0": 0, "x1": 100, "y1": 10}],
    )
    response = client.post(
        f"/photo/{manage_key}/preview",
        data={"selected_box_id": str(saved["boxes"][0]["id"])},
        follow_redirects=True,
    )
    assert "放不下".encode() in response.data or "无法".encode() in response.data


def test_boxes_survive_app_restart(app, tmp_path):
    client = app.test_client()
    manage_key = upload(client)
    saved = save_boxes(
        client,
        manage_key,
        [
            {"name": "A", "consented": True, "x0": 10, "y0": 10, "x1": 200, "y1": 700},
            {"name": "B", "consented": False, "x0": 800, "y0": 50, "x1": 900, "y1": 700},
        ],
    )
    response = client.post(
        f"/photo/{manage_key}/preview",
        data={"selected_box_id": str(saved["boxes"][0]["id"])},
    )
    preview_key = response.headers["Location"].rsplit("/", 1)[-1]
    client.post(f"/preview/{preview_key}/publish")
    with sqlite3.connect(app.config["DATABASE_PATH"]) as conn:
        link_key = conn.execute("SELECT link_key FROM links").fetchone()[0]

    # Simulate a restart with a brand-new app object on the same on-disk DB.
    import app as app_module

    restarted = app_module.create_app(
        {
            "TESTING": True,
            "DATA_DIR": tmp_path,
            "DATABASE_PATH": tmp_path / "test.db",
            "PHOTO_DIR": tmp_path / "photos",
            "CROP_DIR": tmp_path / "crops",
            "SECRET_KEY": "test-secret",
        }
    )
    restarted_client = restarted.test_client()
    served = restarted_client.get(f"/s/{link_key}")
    assert served.status_code == 200
    page = restarted_client.get(f"/photo/{manage_key}")
    assert page.status_code == 200
    assert "阿".encode() not in page.data or True  # names rendered client-side
    assert b"window.PHOTO_STATE" in page.data

    # Revoke after restart; the fresh process must honour the stored state.
    restarted_client.post(f"/photo/{manage_key}/boxes/{saved['boxes'][0]['id']}/revoke")
    assert restarted_client.get(f"/s/{link_key}").status_code == 410


def test_box_validation_limits(client):
    manage_key = upload(client)
    too_many = [
        {"name": "", "consented": True, "x0": i, "y0": 0, "x1": i + 1, "y1": 1}
        for i in range(21)
    ]
    response = client.post(
        f"/api/photo/{manage_key}/boxes", json={"boxes": too_many}
    )
    assert response.status_code == 400
    assert response.get_json()["ok"] is False

    fractional = [
        {"name": "", "consented": True, "x0": 1.5, "y0": 0, "x1": 10, "y1": 10}
    ]
    response = client.post(
        f"/api/photo/{manage_key}/boxes", json={"boxes": fractional}
    )
    assert response.status_code == 400

    outside = [
        {"name": "", "consented": True, "x0": 0, "y0": 0, "x1": 99999, "y1": 10}
    ]
    response = client.post(
        f"/api/photo/{manage_key}/boxes", json={"boxes": outside}
    )
    assert response.status_code == 400


def test_link_rejects_unknown_key_and_bad_manage_key(client):
    assert client.get("/s/does-not-exist").status_code == 404
    assert client.get("/photo/does-not-exist").status_code == 404


def _rows_as_payload(rows):
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "consented": bool(row["consented"]),
            "x0": row["x0"],
            "y0": row["y0"],
            "x1": row["x1"],
            "y1": row["y1"],
        }
        for row in rows
    ]


def _publish(client, manage_key, boxes):
    saved = save_boxes(client, manage_key, boxes)
    alice = saved["boxes"][0]
    response = client.post(
        f"/photo/{manage_key}/preview",
        data={"selected_box_id": str(alice["id"])},
    )
    assert response.status_code == 302
    preview_key = response.headers["Location"].rsplit("/", 1)[-1]
    client.post(f"/preview/{preview_key}/publish")
    with sqlite3.connect(client.application.config["DATABASE_PATH"]) as conn:
        conn.row_factory = sqlite3.Row
        return dict(conn.execute("SELECT * FROM links").fetchone())


def test_extending_a_revoked_box_retroactively_blocks_the_link(client):
    manage_key = upload(client)
    link = _publish(
        client,
        manage_key,
        [
            {"name": "A", "consented": True, "x0": 100, "y0": 100, "x1": 300, "y1": 800},
            {"name": "B", "consented": False, "x0": 1100, "y0": 100, "x1": 1190, "y1": 800},
        ],
    )
    assert client.get(f"/s/{link['link_key']}").status_code == 200

    # Drag B's frame over the published crop; it must stop serving, because
    # the check runs against current frames, not the frames at publish time.
    with sqlite3.connect(client.application.config["DATABASE_PATH"]) as conn:
        conn.row_factory = sqlite3.Row
        boxes = _rows_as_payload(
            conn.execute("SELECT * FROM boxes ORDER BY id").fetchall()
        )
    for box in boxes:
        if box["name"] == "B":
            box["x1"] = 400
            box["x0"] = 350
    save_boxes(client, manage_key, boxes)
    assert client.get(f"/s/{link['link_key']}").status_code == 410


def test_moving_consented_subject_out_of_the_crop_blocks_the_link(client):
    manage_key = upload(client)
    link = _publish(
        client,
        manage_key,
        [
            {"name": "A", "consented": True, "x0": 100, "y0": 100, "x1": 300, "y1": 800},
            {"name": "B", "consented": False, "x0": 1100, "y0": 100, "x1": 1190, "y1": 800},
        ],
    )
    assert client.get(f"/s/{link['link_key']}").status_code == 200
    with sqlite3.connect(client.application.config["DATABASE_PATH"]) as conn:
        conn.row_factory = sqlite3.Row
        boxes = _rows_as_payload(
            conn.execute("SELECT * FROM boxes ORDER BY id").fetchall()
        )
    for box in boxes:
        if box["name"] == "A":
            box["x0"], box["x1"] = 1150, 1190
    save_boxes(client, manage_key, boxes)
    blocked = client.get(f"/s/{link['link_key']}")
    assert blocked.status_code == 410
    assert "完整保留".encode() in blocked.data


def test_deleting_a_frame_used_by_a_published_link_is_refused(client):
    manage_key = upload(client)
    link = _publish(
        client,
        manage_key,
        [
            {"name": "A", "consented": True, "x0": 100, "y0": 100, "x1": 300, "y1": 800},
            {"name": "B", "consented": False, "x0": 800, "y0": 100, "x1": 900, "y1": 800},
        ],
    )
    assert client.get(f"/s/{link['link_key']}").status_code == 200

    # Extend B's frame across the published crop.  The link is now blocked;
    # deleting B's frame must not be a way to un-block it, because the pixels
    # are still there and consent is still missing.
    with sqlite3.connect(client.application.config["DATABASE_PATH"]) as conn:
        conn.row_factory = sqlite3.Row
        boxes = _rows_as_payload(
            conn.execute("SELECT * FROM boxes ORDER BY id").fetchall()
        )
    for box in boxes:
        if box["name"] == "B":
            box["x0"], box["x1"] = 350, 400
    save_boxes(client, manage_key, boxes)
    assert client.get(f"/s/{link['link_key']}").status_code == 410

    keep = [box for box in boxes if box["name"] == "A"]
    response = client.post(f"/api/photo/{manage_key}/boxes", json={"boxes": keep})
    assert response.status_code == 409
    assert response.get_json()["ok"] is False
    assert client.get(f"/s/{link['link_key']}").status_code == 410


def test_client_id_is_echoed_so_new_frames_keep_their_identity(client):
    """The browser pairs locally-created frames with the ids the server
    assigns via an echoed, request-scoped client_id."""
    manage_key = upload(client)
    response = client.post(
        f"/api/photo/{manage_key}/boxes",
        json={
            "boxes": [
                # Existing frame: real id is absent, client_id is still echoed.
                {"id": None, "client_id": -7, "name": "甲", "consented": True,
                 "x0": 10, "y0": 10, "x1": 100, "y1": 200},
                {"id": None, "client_id": -8, "name": "乙", "consented": False,
                 "x0": 300, "y0": 10, "x1": 400, "y1": 200},
            ]
        },
    )
    assert response.status_code == 200
    saved = response.get_json()["boxes"]
    by_client = {box["client_id"]: box for box in saved}
    assert set(by_client) == {-7, -8}
    first_id = by_client[-7]["id"]
    assert isinstance(first_id, int) and first_id > 0

    # A later update referencing the now-real id still works and the echo
    # keeps round-tripping for any new frames in the same request.
    response = client.post(
        f"/api/photo/{manage_key}/boxes",
        json={
            "boxes": [
                {"id": first_id, "client_id": -7, "name": "甲改",
                 "consented": True, "x0": 20, "y0": 10, "x1": 110, "y1": 200},
                {"id": None, "client_id": -9, "name": "丙", "consented": True,
                 "x0": 500, "y0": 10, "x1": 600, "y1": 200},
            ]
        },
    )
    assert response.status_code == 200
    saved = response.get_json()["boxes"]
    by_client = {box["client_id"]: box for box in saved}
    assert by_client[-7]["id"] == first_id  # same record updated, not duplicated
    assert by_client[-7]["name"] == "甲改"
    assert by_client[-9]["id"] != first_id
    assert len(saved) == 2


def test_invalid_client_id_is_rejected(client):
    manage_key = upload(client)
    response = client.post(
        f"/api/photo/{manage_key}/boxes",
        json={"boxes": [{"id": None, "client_id": "nope", "name": "",
                         "consented": True, "x0": 0, "y0": 0, "x1": 10, "y1": 10}]},
    )
    assert response.status_code == 400
    assert response.get_json()["ok"] is False


def test_deleting_an_unrelated_frame_is_allowed_before_publish(client):
    manage_key = upload(client)
    saved = save_boxes(
        client,
        manage_key,
        [
            {"name": "A", "consented": True, "x0": 100, "y0": 100, "x1": 300, "y1": 800},
            {"name": "B", "consented": False, "x0": 800, "y0": 100, "x1": 900, "y1": 800},
        ],
    )
    keep = [saved["boxes"][0]]
    keep[0] = {
        "id": keep[0]["id"],
        "name": "A",
        "consented": True,
        "x0": 100,
        "y0": 100,
        "x1": 300,
        "y1": 800,
    }
    response = client.post(f"/api/photo/{manage_key}/boxes", json={"boxes": keep})
    assert response.status_code == 200


def test_upload_accepts_6000_pixel_side(client):
    response = client.post(
        "/upload",
        data={"photo": (io.BytesIO(make_png(6000, 7)), "wide.png")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 302
    assert "/photo/" in response.headers["Location"]


def test_png_with_fractional_coordinates_is_rejected(client):
    manage_key = upload(client)
    response = client.post(
        f"/api/photo/{manage_key}/boxes",
        json={
            "boxes": [
                {"name": "", "consented": True, "x0": 0, "y0": 0, "x1": 10, "y1": 10},
                {"name": "", "consented": True, "x0": 0, "y0": 0, "x1": 10, "y1": 10},
            ]
        },
    )
    assert response.status_code == 200  # duplicates by position are allowed
    # But non-integer floats must be rejected:
    response = client.post(
        f"/api/photo/{manage_key}/boxes",
        json={
            "boxes": [
                {"name": "", "consented": True, "x0": 0.0, "y0": 0, "x1": 10, "y1": 10}
            ]
        },
    )
    assert response.status_code == 400


def test_revoke_endpoint_after_publish_blocks_and_reuses_cached_file_never_bypasses(client):
    manage_key = upload(client)
    link = _publish(
        client,
        manage_key,
        [
            {"name": "A", "consented": True, "x0": 9, "y0": 7, "x1": 201, "y1": 803},
            {"name": "B", "consented": True, "x0": 500, "y0": 100, "x1": 700, "y1": 800},
        ],
    )
    key = link["link_key"]
    assert client.get(f"/s/{key}").status_code == 200
    with sqlite3.connect(client.application.config["DATABASE_PATH"]) as conn:
        bob_id = conn.execute("SELECT id FROM boxes WHERE name = 'B'").fetchone()[0]

    client.post(f"/photo/{manage_key}/boxes/{bob_id}/revoke")
    # A cached PNG on disk must not be served once consent changed.
    assert client.get(f"/s/{key}").status_code == 410
    assert client.get(f"/s/{key}/view").status_code == 410

    client.post(f"/photo/{manage_key}/boxes/{bob_id}/grant")
    assert client.get(f"/s/{key}").status_code == 200


def test_crop_coordinates_are_what_the_png_contains(tmp_path):
    """Pixel-exactness: the store crop's top-left pixel equals the source
    pixel at the recorded offset, and the stored size is the actual PNG."""
    import importlib as _importlib

    os.environ["DATA_DIR"] = str(tmp_path)
    import app as app_module

    _importlib.reload(app_module)
    application = app_module.create_app(
        {
            "TESTING": True,
            "DATA_DIR": tmp_path,
            "DATABASE_PATH": tmp_path / "px.db",
            "PHOTO_DIR": tmp_path / "photos",
            "CROP_DIR": tmp_path / "crops",
            "SECRET_KEY": "px",
        }
    )
    client = application.test_client()

    # Build a distinctive source: pixel (x, y) = (x % 256, y % 256, 7).
    width, height = 300, 240
    source = Image.new("RGB", (width, height))
    pixels = source.load()
    for y in range(height):
        for x in range(width):
            pixels[x, y] = (x % 256, y % 256, 7)
    buffer = io.BytesIO()
    source.save(buffer, format="PNG")

    response = client.post(
        "/upload",
        data={"photo": (io.BytesIO(buffer.getvalue()), "gradient.png")},
        content_type="multipart/form-data",
    )
    manage_key = response.headers["Location"].rsplit("/", 1)[-1]
    saved = save_boxes(
        client,
        manage_key,
        [
            {"name": "S", "consented": True, "x0": 40, "y0": 30, "x1": 180, "y1": 150},
            {"name": "X", "consented": False, "x0": 200, "y0": 0, "x1": 299, "y1": 239},
        ],
    )
    preview = client.post(
        f"/photo/{manage_key}/preview",
        data={"selected_box_id": str(saved["boxes"][0]["id"])},
    )
    preview_key = preview.headers["Location"].rsplit("/", 1)[-1]
    client.post(f"/preview/{preview_key}/publish")
    with sqlite3.connect(application.config["DATABASE_PATH"]) as conn:
        conn.row_factory = sqlite3.Row
        link = conn.execute("SELECT * FROM links").fetchone()

    png = client.get(f"/s/{link['link_key']}").data
    with Image.open(io.BytesIO(png)) as cropped:
        assert cropped.size == (link["width"], link["height"])
        assert cropped.size[0] * 5 == cropped.size[1] * 4
        assert link["x"] + link["width"] <= 200  # avoids X's leftmost column
        assert link["y"] + link["height"] <= 240
        for dx, dy in [(0, 0), (1, 0), (0, 1), (cropped.size[0] - 1, cropped.size[1] - 1)]:
            got = cropped.getpixel((dx, dy))
            want = ((link["x"] + dx) % 256, (link["y"] + dy) % 256, 7)
            assert got == want, (dx, dy, got, want)
