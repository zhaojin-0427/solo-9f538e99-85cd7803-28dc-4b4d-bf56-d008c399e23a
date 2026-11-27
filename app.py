"""Vertical group-photo covers with pixel-exact consent-aware cropping.

Run locally:  flask --app app run --port 8000
In Docker:    docker compose up --build
"""

from __future__ import annotations

import io
import os
import secrets
import uuid
from pathlib import Path

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.utils import secure_filename

from cropping import Crop, Rect, find_best_crop
from database import Database, utcnow

MAX_SIDE = 6000
MAX_PEOPLE = 20
MAX_UPLOAD_BYTES = 160 * 1024 * 1024
MAX_NAME_LENGTH = 80

# A 6000x6000 PNG is 36M pixels; allow it plus a little, and reject anything
# Pillow would flag as a decompression bomb well below the per-side cap.
Image.MAX_IMAGE_PIXELS = MAX_SIDE * MAX_SIDE + 1_000_000


def human_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes // (1024 * 1024)} MB"
    return f"{num_bytes // 1024} KB"


def _env_path(name: str, default: str) -> Path:
    return Path(os.environ.get(name, default)).resolve()


def _resolve_secret_key(data_dir: Path) -> str:
    """A stable key is required when more than one worker serves flashes.

    Prefer the environment; otherwise persist a generated key in the data
    directory so restarts and worker processes agree.
    """
    from_env = os.environ.get("SECRET_KEY")
    if from_env:
        return from_env
    key_path = data_dir / "secret_key"
    if key_path.exists():
        return key_path.read_text(encoding="ascii").strip()
    key = secrets.token_hex(32)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(key, encoding="ascii")
    try:
        key_path.chmod(0o600)
    except OSError:
        pass
    return key


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    data_dir = _env_path("DATA_DIR", str(Path(__file__).parent / "data"))
    app.config.update(
        DATA_DIR=data_dir,
        DATABASE_PATH=_env_path("DATABASE_PATH", str(data_dir / "app.db")),
        SECRET_KEY=_resolve_secret_key(data_dir),
        MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
        MAX_SIDE=MAX_SIDE,
        MAX_PEOPLE=MAX_PEOPLE,
        PHOTO_DIR=data_dir / "photos",
        CROP_DIR=data_dir / "crops",
    )
    if config:
        app.config.update(config)

    for key in ("DATA_DIR", "PHOTO_DIR", "CROP_DIR"):
        Path(app.config[key]).mkdir(parents=True, exist_ok=True)
    Path(app.config["DATABASE_PATH"]).parent.mkdir(parents=True, exist_ok=True)

    db = Database(str(app.config["DATABASE_PATH"]))
    app.extensions["db"] = db

    # ---------------------------------------------------------------- helpers

    def box_rect(row) -> Rect:
        return Rect(row["x0"], row["y0"], row["x1"], row["y1"])

    def photo_by_key(conn, key: str):
        return conn.execute(
            "SELECT * FROM photos WHERE manage_key = ?", (key,)
        ).fetchone()

    def require_photo(conn, key: str):
        photo = photo_by_key(conn, key)
        if photo is None:
            abort(404)
        return photo

    def photo_boxes(conn, photo_id: int):
        return conn.execute(
            "SELECT * FROM boxes WHERE photo_id = ? ORDER BY id", (photo_id,)
        ).fetchall()

    def validate_crop_state(conn, photo, selected_id: int, crop: Crop) -> tuple[bool, str]:
        """The consent rule used both when publishing and when serving."""
        if photo is None:
            return False, "合照已不存在"
        if selected_id is None:
            return False, "选中人物已不存在或被删除"
        if crop.width <= 0 or crop.height <= 0 or crop.width % 4 or crop.height % 5:
            return False, "裁图尺寸无效"
        if crop.width // 4 != crop.height // 5:
            return False, "裁图不是 4:5"
        rect = crop.rect
        if (
            rect.x0 < 0
            or rect.y0 < 0
            or rect.x1 > photo["width"]
            or rect.y1 > photo["height"]
        ):
            return False, "裁框超出原图范围"

        selected = conn.execute(
            "SELECT * FROM boxes WHERE id = ? AND photo_id = ?",
            (selected_id, photo["id"]),
        ).fetchone()
        if selected is None:
            return False, "选中人物已不存在或被删除"
        if not selected["consented"]:
            return False, "选中人物的公开授权已撤回"
        if not rect.contains(box_rect(selected)):
            return False, "裁框未能完整保留选中人物"

        revoked = conn.execute(
            "SELECT * FROM boxes WHERE photo_id = ? AND consented = 0", (photo["id"],)
        ).fetchall()
        for person in revoked:
            if rect.intersects(box_rect(person)):
                return False, "裁图覆盖了未授权人物"
        return True, ""

    def preview_payload(conn, preview) -> dict:
        photo = conn.execute(
            "SELECT * FROM photos WHERE id = ?", (preview["photo_id"],)
        ).fetchone()
        selected = None
        if preview["selected_box_id"] is not None:
            selected = conn.execute(
                "SELECT * FROM boxes WHERE id = ?", (preview["selected_box_id"],)
            ).fetchone()
        crop = Crop(preview["x"], preview["y"], preview["width"], preview["height"])
        valid, reason = validate_crop_state(
            conn, photo, preview["selected_box_id"], crop
        )
        return {
            "preview": preview,
            "photo": photo,
            "selected": selected,
            "crop": crop,
            "valid": valid,
            "reason": reason,
        }

    def link_payload(conn, link) -> dict:
        photo = conn.execute(
            "SELECT * FROM photos WHERE id = ?", (link["photo_id"],)
        ).fetchone()
        selected = None
        if link["selected_box_id"] is not None:
            selected = conn.execute(
                "SELECT * FROM boxes WHERE id = ?", (link["selected_box_id"],)
            ).fetchone()
        crop = Crop(link["x"], link["y"], link["width"], link["height"])
        valid, reason = validate_crop_state(
            conn, photo, link["selected_box_id"], crop
        )
        return {
            "link": link,
            "photo": photo,
            "selected": selected,
            "crop": crop,
            "valid": valid,
            "reason": reason,
            "url": url_for("shared_image", link_key=link["link_key"], _external=True),
        }

    def crop_cache_path(photo, crop: Crop, cache_name: str) -> Path:
        return Path(app.config["CROP_DIR"]) / f"{cache_name}.png"

    def crop_file(photo, crop: Crop, cache_name: str) -> bytes:
        cache_path = crop_cache_path(photo, crop, cache_name)
        if cache_path.exists():
            return cache_path.read_bytes()
        source = Path(app.config["DATA_DIR"]) / photo["stored_path"]
        with Image.open(source) as image:
            image.load()
            box = (crop.x, crop.y, crop.x + crop.width, crop.y + crop.height)
            cropped = image.crop(box)
            buffer = io.BytesIO()
            cropped.save(buffer, format="PNG")
        payload = buffer.getvalue()
        temp = cache_path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        temp.write_bytes(payload)
        os.replace(temp, cache_path)
        return payload

    def crop_response(photo, crop: Crop, cache_name: str, download_name: str):
        payload = crop_file(photo, crop, cache_name)
        response = send_file(
            io.BytesIO(payload),
            mimetype="image/png",
            as_attachment=False,
            download_name=download_name,
            max_age=0,
        )
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response

    def parse_boxes(payload):
        """Validate the whole editor state from the JSON body."""
        if not isinstance(payload, dict) or not isinstance(payload.get("boxes"), list):
            return None, "提交格式不正确"
        boxes = payload["boxes"]
        if len(boxes) > MAX_PEOPLE:
            return None, f"人物框最多 {MAX_PEOPLE} 个"
        cleaned = []
        seen_ids = set()
        for index, item in enumerate(boxes, start=1):
            if not isinstance(item, dict):
                return None, f"第 {index} 个框格式不正确"
            name = item.get("name", "")
            if not isinstance(name, str):
                return None, f"第 {index} 个框的姓名格式不正确"
            name = name.strip()
            if len(name) > MAX_NAME_LENGTH:
                return None, f"第 {index} 个框的姓名过长（最多 {MAX_NAME_LENGTH} 字）"
            consented = item.get("consented", False)
            if not isinstance(consented, bool):
                return None, f"第 {index} 个框的授权状态格式不正确"
            coords = []
            for field in ("x0", "y0", "x1", "y1"):
                value = item.get(field)
                if type(value) is not int:
                    return None, f"第 {index} 个框的坐标必须是整数像素"
                coords.append(value)
            x0, y0, x1, y1 = coords
            if x0 < 0 or y0 < 0 or x1 <= x0 or y1 <= y0:
                return None, f"第 {index} 个框的坐标无效"
            box_id = item.get("id")
            if box_id is not None:
                if type(box_id) is not int:
                    return None, f"第 {index} 个框的编号无效"
                if box_id in seen_ids:
                    return None, f"第 {index} 个框重复"
                seen_ids.add(box_id)
            # Echoed back in the response so the browser can pair a frame
            # created locally (negative temp id) with its assigned real id,
            # even while it keeps editing during the in-flight request.
            client_id = item.get("client_id")
            if client_id is not None and type(client_id) is not int:
                return None, f"第 {index} 个框的临时编号无效"
            cleaned.append(
                {
                    "id": box_id,
                    "client_id": client_id,
                    "name": name,
                    "consented": consented,
                    "x0": x0,
                    "y0": y0,
                    "x1": x1,
                    "y1": y1,
                }
            )
        return cleaned, ""

    # ---------------------------------------------------------------- routes

    @app.get("/")
    def index():
        return render_template("index.html", max_side=MAX_SIDE, max_people=MAX_PEOPLE)

    @app.post("/upload")
    def upload():
        file = request.files.get("photo")
        if file is None or not file.filename:
            flash("请选择一张 PNG 合照。", "error")
            return redirect(url_for("index"))

        try:
            raw = file.read()
        except Exception:
            flash("读取上传文件失败，请重试。", "error")
            return redirect(url_for("index"))
        if not raw:
            flash("上传的文件是空的。", "error")
            return redirect(url_for("index"))

        try:
            with Image.open(io.BytesIO(raw)) as image:
                if image.format != "PNG":
                    flash("只接受 PNG 图片。", "error")
                    return redirect(url_for("index"))
                if getattr(image, "n_frames", 1) > 1:
                    flash("不支持动图 PNG，请上传单张合照。", "error")
                    return redirect(url_for("index"))
                width, height = image.size
                if width <= 0 or height <= 0:
                    flash("图片尺寸无效。", "error")
                    return redirect(url_for("index"))
                if width > MAX_SIDE or height > MAX_SIDE:
                    flash(
                        f"图片边长不能超过 {MAX_SIDE} 像素（当前 {width}×{height}）。",
                        "error",
                    )
                    return redirect(url_for("index"))
                image.load()
                image = ImageOps.exif_transpose(image)
                width, height = image.size
                if width > MAX_SIDE or height > MAX_SIDE:
                    flash(
                        f"图片边长不能超过 {MAX_SIDE} 像素（当前 {width}×{height}）。",
                        "error",
                    )
                    return redirect(url_for("index"))
                stored_name = f"photos/{uuid.uuid4().hex}.png"
                destination = Path(app.config["DATA_DIR"]) / stored_name
                destination.parent.mkdir(parents=True, exist_ok=True)
                temp = destination.with_suffix(f".{uuid.uuid4().hex}.tmp")
                image.save(temp, format="PNG")
                os.replace(temp, destination)
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            flash("无法解析该图片，请确认是有效的 PNG 文件。", "error")
            return redirect(url_for("index"))

        manage_key = secrets.token_urlsafe(18)
        display_name = secure_filename(file.filename) or "group-photo.png"
        with db.connect() as conn:
            conn.execute(
                """
                INSERT INTO photos
                    (manage_key, orig_name, width, height, stored_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    manage_key,
                    display_name[:160],
                    width,
                    height,
                    stored_name,
                    utcnow(),
                ),
            )
        return redirect(url_for("manage", manage_key=manage_key))

    @app.get("/photo/<manage_key>")
    def manage(manage_key: str):
        with db.connect() as conn:
            photo = require_photo(conn, manage_key)
            boxes = photo_boxes(conn, photo["id"])
            previews = conn.execute(
                """
                SELECT * FROM previews WHERE photo_id = ?
                ORDER BY id DESC LIMIT 20
                """,
                (photo["id"],),
            ).fetchall()
            links = conn.execute(
                "SELECT * FROM links WHERE photo_id = ? ORDER BY id DESC",
                (photo["id"],),
            ).fetchall()
            link_rows = [link_payload(conn, link) for link in links]
            preview_rows = [preview_payload(conn, preview) for preview in previews]

        boxes_json = [
            {
                "id": box["id"],
                "name": box["name"],
                "consented": bool(box["consented"]),
                "x0": box["x0"],
                "y0": box["y0"],
                "x1": box["x1"],
                "y1": box["y1"],
            }
            for box in boxes
        ]
        return render_template(
            "manage.html",
            photo=photo,
            boxes=boxes,
            boxes_json=boxes_json,
            previews=preview_rows,
            links=link_rows,
            max_people=MAX_PEOPLE,
            saved_count=len(boxes),
        )

    @app.get("/photo/<manage_key>/original.png")
    def original(manage_key: str):
        with db.connect() as conn:
            photo = require_photo(conn, manage_key)
        path = Path(app.config["DATA_DIR"]) / photo["stored_path"]
        response = send_file(path, mimetype="image/png", max_age=0)
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    @app.get("/api/photo/<manage_key>/boxes")
    def list_boxes(manage_key: str):
        with db.connect() as conn:
            photo = require_photo(conn, manage_key)
            boxes = photo_boxes(conn, photo["id"])
        return jsonify(
            {
                "ok": True,
                "boxes": [
                    {
                        "id": box["id"],
                        "name": box["name"],
                        "consented": bool(box["consented"]),
                        "x0": box["x0"],
                        "y0": box["y0"],
                        "x1": box["x1"],
                        "y1": box["y1"],
                    }
                    for box in boxes
                ],
            }
        )

    @app.post("/api/photo/<manage_key>/boxes")
    def save_boxes(manage_key: str):
        body = request.get_json(silent=True)
        boxes, error = parse_boxes(body)
        if error:
            return jsonify({"ok": False, "error": error}), 400

        with db.connect() as conn:
            photo = require_photo(conn, manage_key)
            for box in boxes:
                if box["x1"] > photo["width"] or box["y1"] > photo["height"]:
                    return (
                        jsonify({"ok": False, "error": "人物框超出了图片范围"}),
                        400,
                    )
                if box["x0"] < 0 or box["y0"] < 0:
                    return (
                        jsonify({"ok": False, "error": "人物框超出了图片范围"}),
                        400,
                    )

            existing = {
                row["id"]: row
                for row in conn.execute(
                    "SELECT * FROM boxes WHERE photo_id = ?", (photo["id"],)
                ).fetchall()
            }
            submitted_ids = {box["id"] for box in boxes if box["id"] is not None}
            unknown = submitted_ids - set(existing)
            if unknown:
                return jsonify({"ok": False, "error": "包含未知的人物框编号"}), 400

            removed = set(existing) - submitted_ids
            if removed:
                # Deleting a person's frame would erase the record that their
                # pixels must stay out of a published crop, so a published
                # link can never be re-verified afterwards.  Refuse deletion
                # while any published link depends on the frame.
                published = conn.execute(
                    "SELECT * FROM links WHERE photo_id = ?", (photo["id"],)
                ).fetchall()
                for box_id in removed:
                    deleted_rect = box_rect(existing[box_id])
                    for link in published:
                        dependent = link["selected_box_id"] == box_id
                        if not dependent:
                            link_crop = Crop(
                                link["x"], link["y"], link["width"], link["height"]
                            )
                            dependent = link_crop.rect.intersects(deleted_rect)
                        if dependent:
                            return (
                                jsonify(
                                    {
                                        "ok": False,
                                        "error": (
                                            "该人物框与已发布链接 "
                                            f"{link['link_key'][:8]}… 相关，删除后"
                                            "无法再按授权复查那张裁图。请保留该框，"
                                            "取消“同意公开”即可让它停止供图；"
                                            "或删除对应链接后再试。"
                                        ),
                                    }
                                ),
                                409,
                            )

                # Unpublished drafts that overlap a deleted frame could never
                # be re-verified either; drop those drafts with the frame.
                for preview in conn.execute(
                    "SELECT * FROM previews WHERE photo_id = ?", (photo["id"],)
                ).fetchall():
                    has_link = conn.execute(
                        "SELECT 1 FROM links WHERE preview_id = ?", (preview["id"],)
                    ).fetchone()
                    if has_link:
                        continue
                    preview_crop = Crop(
                        preview["x"], preview["y"], preview["width"], preview["height"]
                    )
                    if any(
                        preview_crop.rect.intersects(box_rect(existing[box_id]))
                        for box_id in removed
                    ):
                        conn.execute(
                            "DELETE FROM previews WHERE id = ?", (preview["id"],)
                        )

                placeholders = ",".join("?" for _ in removed)
                conn.execute(
                    f"DELETE FROM boxes WHERE id IN ({placeholders})",
                    tuple(removed),
                )

            now = utcnow()
            for box in boxes:
                if box["id"] is not None:
                    conn.execute(
                        """
                        UPDATE boxes
                        SET name = ?, consented = ?, x0 = ?, y0 = ?, x1 = ?, y1 = ?
                        WHERE id = ? AND photo_id = ?
                        """,
                        (
                            box["name"],
                            int(box["consented"]),
                            box["x0"],
                            box["y0"],
                            box["x1"],
                            box["y1"],
                            box["id"],
                            photo["id"],
                        ),
                    )
                else:
                    cursor = conn.execute(
                        """
                        INSERT INTO boxes
                            (photo_id, name, x0, y0, x1, y1, consented, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            photo["id"],
                            box["name"],
                            box["x0"],
                            box["y0"],
                            box["x1"],
                            box["y1"],
                            int(box["consented"]),
                            now,
                        ),
                    )
                    box["id"] = cursor.lastrowid

            saved = photo_boxes(conn, photo["id"])
            # Map real ids back to the browser's temp ids.
            client_ids = {
                box["id"]: box["client_id"] for box in boxes if box["client_id"] is not None
            }

        return jsonify(
            {
                "ok": True,
                "boxes": [
                    {
                        "id": box["id"],
                        "client_id": client_ids.get(box["id"]),
                        "name": box["name"],
                        "consented": bool(box["consented"]),
                        "x0": box["x0"],
                        "y0": box["y0"],
                        "x1": box["x1"],
                        "y1": box["y1"],
                    }
                    for box in saved
                ],
            }
        )

    @app.post("/photo/<manage_key>/boxes/<int:box_id>/revoke")
    def revoke_box(manage_key: str, box_id: int):
        with db.connect() as conn:
            photo = require_photo(conn, manage_key)
            cursor = conn.execute(
                "UPDATE boxes SET consented = 0 WHERE id = ? AND photo_id = ?",
                (box_id, photo["id"]),
            )
            if cursor.rowcount == 0:
                abort(404)
        flash("已撤回该人物的公开授权。分享链接将按当前授权重新检查。", "success")
        return redirect(url_for("manage", manage_key=manage_key) + "#people")

    @app.post("/photo/<manage_key>/boxes/<int:box_id>/grant")
    def grant_box(manage_key: str, box_id: int):
        with db.connect() as conn:
            photo = require_photo(conn, manage_key)
            cursor = conn.execute(
                "UPDATE boxes SET consented = 1 WHERE id = ? AND photo_id = ?",
                (box_id, photo["id"]),
            )
            if cursor.rowcount == 0:
                abort(404)
        flash("已恢复该人物的公开授权；旧链接会重新按当前授权检查。", "success")
        return redirect(url_for("manage", manage_key=manage_key) + "#people")

    @app.post("/photo/<manage_key>/preview")
    def make_preview(manage_key: str):
        try:
            selected_id = int(request.form.get("selected_box_id", ""))
        except ValueError:
            flash("请选择一位已授权的人物。", "error")
            return redirect(url_for("manage", manage_key=manage_key))

        with db.connect() as conn:
            photo = require_photo(conn, manage_key)
            boxes = photo_boxes(conn, photo["id"])
            selected = next((box for box in boxes if box["id"] == selected_id), None)
            if selected is None:
                flash("选中的人物不存在。", "error")
                return redirect(url_for("manage", manage_key=manage_key))
            if not selected["consented"]:
                flash("只有已授权公开的人物才能作为裁图主角。", "error")
                return redirect(url_for("manage", manage_key=manage_key))

            forbidden = [box_rect(box) for box in boxes if not box["consented"]]
            crop = find_best_crop(
                photo["width"], photo["height"], box_rect(selected), forbidden
            )
            if crop is None:
                without_people = find_best_crop(
                    photo["width"], photo["height"], box_rect(selected), []
                )
                if without_people is None:
                    reason = (
                        "选中人物的框无法被任何整像素 4:5 裁框完整包含"
                        "（图片太小或人物框过大）。"
                    )
                else:
                    reason = (
                        "要完整保留选中人物，就放不下一个不包含任何未授权人物像素的"
                        " 4:5 裁框。请调整人物框，或先处理授权。"
                    )
                flash(reason, "error")
                return redirect(url_for("manage", manage_key=manage_key) + "#people")

            preview_key = secrets.token_urlsafe(18)
            # Drop older drafts so a re-run replaces the previous preview
            # instead of piling up stale, unpublishable candidates.
            for old in conn.execute(
                "SELECT * FROM previews WHERE photo_id = ?", (photo["id"],)
            ).fetchall():
                has_link = conn.execute(
                    "SELECT 1 FROM links WHERE preview_id = ?", (old["id"],)
                ).fetchone()
                if not has_link:
                    conn.execute("DELETE FROM previews WHERE id = ?", (old["id"],))
            conn.execute(
                """
                INSERT INTO previews
                    (preview_key, photo_id, selected_box_id, x, y, width, height, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    preview_key,
                    photo["id"],
                    selected["id"],
                    crop.x,
                    crop.y,
                    crop.width,
                    crop.height,
                    utcnow(),
                ),
            )
        return redirect(url_for("preview_page", preview_key=preview_key))

    @app.get("/preview/<preview_key>")
    def preview_page(preview_key: str):
        with db.connect() as conn:
            preview = conn.execute(
                "SELECT * FROM previews WHERE preview_key = ?", (preview_key,)
            ).fetchone()
            if preview is None:
                abort(404)
            payload = preview_payload(conn, preview)
            link = conn.execute(
                "SELECT * FROM links WHERE preview_id = ?", (preview["id"],)
            ).fetchone()
        return render_template(
            "preview.html",
            preview=preview,
            link=link,
            **{
                key: payload[key]
                for key in ("photo", "selected", "crop", "valid", "reason")
            },
        )

    @app.get("/preview/<preview_key>.png")
    def preview_image(preview_key: str):
        with db.connect() as conn:
            preview = conn.execute(
                "SELECT * FROM previews WHERE preview_key = ?", (preview_key,)
            ).fetchone()
            if preview is None:
                abort(404)
            payload = preview_payload(conn, preview)
        if not payload["valid"]:
            response = app.response_class(
                "该预览已不符合当前授权，不能继续展示。", status=409, mimetype="text/plain"
            )
            response.headers["Cache-Control"] = "no-store"
            return response
        return crop_response(
            payload["photo"],
            payload["crop"],
            f"preview-{preview_key}",
            "group-photo-preview.png",
        )

    @app.post("/preview/<preview_key>/publish")
    def publish_preview(preview_key: str):
        with db.connect() as conn:
            preview = conn.execute(
                "SELECT * FROM previews WHERE preview_key = ?", (preview_key,)
            ).fetchone()
            if preview is None:
                abort(404)
            payload = preview_payload(conn, preview)
            if not payload["valid"]:
                flash(
                    f"不能发布旧预览：{payload['reason']}。请按当前授权重新找框。",
                    "error",
                )
                return redirect(url_for("preview_page", preview_key=preview_key))

            existing = conn.execute(
                "SELECT * FROM links WHERE preview_id = ?", (preview["id"],)
            ).fetchone()
            if existing is None:
                link_key = secrets.token_urlsafe(18)
                conn.execute(
                    """
                    INSERT INTO links
                        (link_key, preview_id, photo_id, selected_box_id,
                         x, y, width, height, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        link_key,
                        preview["id"],
                        preview["photo_id"],
                        preview["selected_box_id"],
                        preview["x"],
                        preview["y"],
                        preview["width"],
                        preview["height"],
                        utcnow(),
                    ),
                )
                flash("固定链接已生成，读者打开即得到裁出的 PNG。", "success")
            else:
                link_key = existing["link_key"]
                flash("该预览已有固定链接。", "success")
            photo = payload["photo"]
        return redirect(url_for("manage", manage_key=photo["manage_key"]) + "#links")

    @app.get("/s/<link_key>")
    def shared_image(link_key: str):
        with db.connect() as conn:
            link = conn.execute(
                "SELECT * FROM links WHERE link_key = ?", (link_key,)
            ).fetchone()
            if link is None:
                abort(404)
            payload = link_payload(conn, link)
        if not payload["valid"]:
            response = app.response_class(
                render_template(
                    "link_blocked.html",
                    reason=payload["reason"],
                    link_key=link_key,
                ),
                status=410,
                mimetype="text/html",
            )
            response.headers["Cache-Control"] = "no-store, max-age=0"
            response.headers["X-Robots-Tag"] = "noindex, nofollow"
            return response
        return crop_response(
            payload["photo"],
            payload["crop"],
            f"link-{link_key}",
            "group-photo-4x5.png",
        )

    @app.get("/s/<link_key>/view")
    def shared_view(link_key: str):
        with db.connect() as conn:
            link = conn.execute(
                "SELECT * FROM links WHERE link_key = ?", (link_key,)
            ).fetchone()
            if link is None:
                abort(404)
            payload = link_payload(conn, link)
        if not payload["valid"]:
            return (
                render_template(
                    "link_blocked.html",
                    reason=payload["reason"],
                    link_key=link_key,
                ),
                410,
            )
        return render_template("shared.html", **payload)

    @app.get("/healthz")
    def healthz():
        with db.connect() as conn:
            conn.execute("SELECT 1")
        return jsonify({"ok": True})

    @app.errorhandler(413)
    def too_large(error):
        flash(
            f"文件超过 {human_size(MAX_UPLOAD_BYTES)} 上限，请换一张更小的 PNG。",
            "error",
        )
        return redirect(url_for("index"))

    @app.errorhandler(404)
    def not_found(error):
        return render_template("not_found.html"), 404

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), debug=False)
