/* Group-photo box editor.
 *
 * Image coordinates are always integer pixels in the original PNG's space.
 * The displayed image may be scaled to fit; pointer positions are converted
 * to image pixels and rounded to the nearest edge before being stored.
 */
(function () {
  "use strict";

  var state = window.PHOTO_STATE || {};
  var imageW = state.image.width;
  var imageH = state.image.height;
  var maxPeople = state.maxPeople || 20;

  var host = document.getElementById("canvas-host");
  var img = document.getElementById("photo-img");
  var overlay = document.getElementById("overlay");
  var boxList = document.getElementById("box-list");
  var select = document.getElementById("selected-box");
  var statusEl = document.getElementById("status-notice");
  var saveState = document.getElementById("save-state");
  var saveButton = document.getElementById("save-boxes");
  var previewForm = document.getElementById("preview-form");
  var zoomLabel = document.getElementById("zoom-label");

  if (!host || !img || !overlay) { return; }

  var boxes = (state.boxes || []).map(function (box) {
    return { id: box.id, name: box.name, consented: !!box.consented,
             x0: box.x0, y0: box.y0, x1: box.x1, y1: box.y1 };
  });
  var nextTempId = -1;
  var activeId = null;
  var dirty = false;
  var zoom = 1; // 0 means fit-width

  img.src = host.getAttribute("data-src");

  function clamp(v, lo, hi) { return Math.min(Math.max(v, lo), hi); }

  function displayScale() {
    if (!img.clientWidth) { return 1; }
    return img.clientWidth / imageW;
  }

  function toImage(clientX, clientY) {
    var rect = img.getBoundingClientRect();
    var scale = displayScale();
    return {
      x: clamp(Math.round((clientX - rect.left) / scale), 0, imageW),
      y: clamp(Math.round((clientY - rect.top) / scale), 0, imageH)
    };
  }

  function setStatus(text, kind) {
    statusEl.textContent = text || "";
    statusEl.className = "status-notice" + (kind ? " " + kind : "");
  }

  function markDirty(value) {
    dirty = value;
    if (saveState) {
      saveState.textContent = value ? "有未保存的修改" : "改动已保存";
      saveState.className = "hint" + (value ? " dirty" : "");
    }
  }

  function findBox(id) {
    for (var i = 0; i < boxes.length; i++) { if (boxes[i].id === id) { return boxes[i]; } }
    return null;
  }

  function label(box, index) {
    var name = (box.name || "").trim();
    var shown = name || ("人物 " + (index + 1));
    return shown + (box.consented ? " · 已授权" : " · 未授权");
  }

  function applyZoomLabel() {
    if (!zoomLabel) { return; }
    if (zoom === 1) {
      zoomLabel.textContent = "缩放：适应宽度（" + Math.round(displayScale() * 100) + "%）";
    } else {
      zoomLabel.textContent = "缩放：" + Math.round(zoom * displayScale() * 100) + "%";
    }
  }

  // ------------------------------------------------------------- rendering

  function renderOverlay() {
    overlay.innerHTML = "";
    var scale = displayScale();
    boxes.forEach(function (box, index) {
      var el = document.createElement("div");
      el.className = "person-box" + (box.consented ? "" : " revoked") +
                     (box.id === activeId ? " selected" : "");
      el.style.left = (box.x0 * scale) + "px";
      el.style.top = (box.y0 * scale) + "px";
      el.style.width = Math.max(1, (box.x1 - box.x0) * scale) + "px";
      el.style.height = Math.max(1, (box.y1 - box.y0) * scale) + "px";
      el.dataset.id = String(box.id);

      var tag = document.createElement("span");
      tag.className = "tag";
      tag.textContent = label(box, index);
      el.appendChild(tag);

      ["nw", "n", "ne", "w", "e", "sw", "s", "se"].forEach(function (handle) {
        var h = document.createElement("span");
        h.className = "handle";
        h.dataset.handle = handle;
        h.dataset.id = String(box.id);
        el.appendChild(h);
      });

      overlay.appendChild(el);
    });
  }

  function renderList() {
    boxList.innerHTML = "";
    boxes.forEach(function (box, index) {
      var row = document.createElement("div");
      row.className = "box-row" + (box.consented ? "" : " revoked") +
                      (box.id === activeId ? " selected" : "");
      row.dataset.id = String(box.id);

      var swatch = document.createElement("button");
      swatch.type = "button";
      swatch.className = "swatch";
      swatch.title = "在图中定位";
      swatch.setAttribute("aria-label", "定位 " + label(box, index));
      swatch.addEventListener("click", function () {
        activeId = box.id;
        renderAll();
        select.value = "";
        var el = overlay.querySelector('[data-id="' + box.id + '"].person-box');
        if (el && el.scrollIntoView) { el.scrollIntoView({ block: "center", inline: "center" }); }
      });

      var nameInput = document.createElement("input");
      nameInput.type = "text";
      nameInput.maxLength = 80;
      nameInput.value = box.name || "";
      nameInput.placeholder = "姓名或称呼（可选）";
      nameInput.setAttribute("aria-label", "第 " + (index + 1) + " 位人物的姓名");
      nameInput.addEventListener("input", function () {
        box.name = nameInput.value;
        markDirty(true);
        renderOverlay();
      });

      var consentLabel = document.createElement("label");
      consentLabel.className = "consent";
      var consent = document.createElement("input");
      consent.type = "checkbox";
      consent.checked = !!box.consented;
      consent.addEventListener("change", function () {
        box.consented = consent.checked;
        markDirty(true);
        renderAll();
      });
      consentLabel.appendChild(consent);
      consentLabel.appendChild(document.createTextNode("同意公开"));

      var coords = document.createElement("span");
      coords.className = "coords";
      coords.textContent = "(" + box.x0 + "," + box.y0 + ")–(" + box.x1 + "," + box.y1 + ") " +
                           (box.x1 - box.x0) + "×" + (box.y1 - box.y0);

      var actions = document.createElement("span");
      actions.className = "row-actions";

      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "ghost small";
      remove.textContent = "删除";
      remove.addEventListener("click", function () {
        boxes = boxes.filter(function (b) { return b.id !== box.id; });
        if (activeId === box.id) { activeId = null; }
        markDirty(true);
        renderAll();
      });
      actions.appendChild(remove);

      row.appendChild(swatch);
      row.appendChild(nameInput);
      row.appendChild(consentLabel);
      if (box.id > 0) {
        var revokeForm = document.createElement("form");
        revokeForm.method = "post";
        revokeForm.className = "inline-form";
        revokeForm.action = state.revokeUrl + box.id + "/revoke";
        var revokeBtn = document.createElement("button");
        revokeBtn.type = "submit";
        revokeBtn.className = "danger small";
        revokeBtn.textContent = "撤回";
        revokeForm.appendChild(revokeBtn);
        actions.appendChild(revokeForm);
      }
      row.appendChild(actions);

      // Second line with coords
      var metaRow = document.createElement("div");
      metaRow.style.gridColumn = "2 / -1";
      metaRow.appendChild(coords);
      row.appendChild(metaRow);

      boxList.appendChild(row);
    });

    var consented = boxes.filter(function (b) { return b.consented && b.id > 0; });
    select.innerHTML = "";
    var placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = consented.length
      ? "— 选择一位已授权的人 —"
      : "— 暂无已保存的已授权人物 —";
    select.appendChild(placeholder);
    consented.forEach(function (box) {
      var opt = document.createElement("option");
      opt.value = String(box.id);
      var index = boxes.indexOf(box);
      opt.textContent = label(box, index);
      select.appendChild(opt);
    });
    if (activeId && findBox(activeId) && findBox(activeId).consented && findBox(activeId).id > 0) {
      select.value = String(activeId);
    }
  }

  function renderAll() {
    renderOverlay();
    renderList();
    applyZoomLabel();
  }

  // ---------------------------------------------------------------- zoom

  function fitWidth() {
    var shell = host.parentElement;
    var available = shell ? shell.clientWidth - 22 : 0;
    if (!available || available < 40) { return imageW; }
    return Math.min(imageW, available);
  }

  function applyZoom() {
    if (zoom === 1) {
      img.style.width = Math.round(fitWidth()) + "px";
      img.style.height = "";
    } else {
      img.style.width = Math.round(imageW * zoom) + "px";
      img.style.height = "";
    }
    // Force layout so clientWidth is fresh before overlays are positioned.
    void img.offsetWidth;
    renderOverlay();
    applyZoomLabel();
  }

  window.addEventListener("resize", function () {
    if (zoom === 1) { applyZoom(); }
  });

  var zoomReset = document.getElementById("zoom-reset");
  var zoomIn = document.getElementById("zoom-in");
  var zoomOut = document.getElementById("zoom-out");
  if (zoomReset) { zoomReset.addEventListener("click", function () { zoom = 1; applyZoom(); }); }
  if (zoomIn) {
    zoomIn.addEventListener("click", function () {
      zoom = Math.min(4, displayScale() * 1.25); applyZoom();
    });
  }
  if (zoomOut) {
    zoomOut.addEventListener("click", function () {
      zoom = Math.max(0.05, displayScale() / 1.25); applyZoom();
    });
  }

  // ----------------------------------------------------------- interaction

  var drag = null;

  function clampBox(box) {
    box.x0 = clamp(box.x0, 0, imageW);
    box.x1 = clamp(box.x1, 0, imageW);
    box.y0 = clamp(box.y0, 0, imageH);
    box.y1 = clamp(box.y1, 0, imageH);
  }

  overlay.addEventListener("pointerdown", function (event) {
    if (event.button !== 0) { return; }
    event.preventDefault();
    overlay.setPointerCapture(event.pointerId);

    var handleTarget = event.target.closest("[data-handle]");
    var boxTarget = event.target.closest(".person-box");
    var pos = toImage(event.clientX, event.clientY);

    if (handleTarget) {
      var box = findBox(Number(handleTarget.dataset.id));
      if (!box) { return; }
      activeId = box.id;
      drag = { mode: "resize", handle: handleTarget.dataset.handle, id: box.id,
               start: pos, original: { x0: box.x0, y0: box.y0, x1: box.x1, y1: box.y1 } };
      renderAll();
      return;
    }

    if (boxTarget) {
      var existing = findBox(Number(boxTarget.dataset.id));
      if (!existing) { return; }
      activeId = existing.id;
      drag = { mode: "move", id: existing.id, start: pos,
               original: { x0: existing.x0, y0: existing.y0, x1: existing.x1, y1: existing.y1 } };
      renderAll();
      return;
    }

    if (boxes.length >= maxPeople) {
      setStatus("已达到 " + maxPeople + " 人上限，不能再加框。", "error");
      return;
    }

    var newBox = { id: nextTempId--, name: "", consented: false,
                   x0: pos.x, y0: pos.y, x1: pos.x, y1: pos.y };
    boxes.push(newBox);
    activeId = newBox.id;
    drag = { mode: "create", id: newBox.id, start: pos };
    renderAll();
    setStatus("拖出一个矩形；松开后到下方列表里填写姓名并勾选授权。");
  });

  overlay.addEventListener("pointermove", function (event) {
    if (!drag) { return; }
    event.preventDefault();
    var pos = toImage(event.clientX, event.clientY);
    var box = findBox(drag.id);
    if (!box) { return; }

    if (drag.mode === "create") {
      box.x0 = Math.min(drag.start.x, pos.x);
      box.x1 = Math.max(drag.start.x, pos.x);
      box.y0 = Math.min(drag.start.y, pos.y);
      box.y1 = Math.max(drag.start.y, pos.y);
    } else if (drag.mode === "move") {
      var dx = pos.x - drag.start.x;
      var dy = pos.y - drag.start.y;
      var w = drag.original.x1 - drag.original.x0;
      var h = drag.original.y1 - drag.original.y0;
      box.x0 = clamp(drag.original.x0 + dx, 0, imageW - w);
      box.x1 = box.x0 + w;
      box.y0 = clamp(drag.original.y0 + dy, 0, imageH - h);
      box.y1 = box.y0 + h;
    } else if (drag.mode === "resize") {
      var o = drag.original;
      var x0 = o.x0, y0 = o.y0, x1 = o.x1, y1 = o.y1;
      var handle = drag.handle;
      if (handle.indexOf("w") !== -1) { x0 = Math.min(pos.x, x1 - 1); }
      if (handle.indexOf("e") !== -1) { x1 = Math.max(pos.x, x0 + 1); }
      if (handle.indexOf("n") !== -1) { y0 = Math.min(pos.y, y1 - 1); }
      if (handle.indexOf("s") !== -1) { y1 = Math.max(pos.y, y0 + 1); }
      box.x0 = x0; box.y0 = y0; box.x1 = x1; box.y1 = y1;
    }

    clampBox(box);
    renderOverlay();
    markDirty(true);
  });

  function finishDrag() {
    if (!drag) { return; }
    var box = findBox(drag.id);
    drag = null;
    if (!box) { return; }
    // A click with no movement (or a hair-thin drag) should not create a
    // stray frame; a genuinely drawn small frame is kept because the
    // requirement allows small people in a packed group photo.
    if (box.x1 - box.x0 < 1 || box.y1 - box.y0 < 1) {
      boxes = boxes.filter(function (b) { return b.id !== box.id; });
      activeId = null;
      renderAll();
      setStatus("点击没有拖出面积，已忽略；请按住并拖动出人物区域。", "error");
      return;
    }
    markDirty(true);
    renderAll();
  }

  overlay.addEventListener("pointerup", finishDrag);
  overlay.addEventListener("pointercancel", finishDrag);

  // -------------------------------------------------------------- saving

  function payload() {
    return {
      boxes: boxes.map(function (box) {
        return {
          id: box.id > 0 ? box.id : null,
          name: box.name || "",
          consented: !!box.consented,
          x0: box.x0, y0: box.y0, x1: box.x1, y1: box.y1
        };
      })
    };
  }

  function save() {
    if (saveButton) { saveButton.disabled = true; }
    setStatus("正在保存…");
    fetch(state.saveUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload())
    }).then(function (response) {
      return response.json().then(function (data) { return { ok: response.ok, data: data }; });
    }).then(function (result) {
      if (!result.ok || !result.data.ok) {
        throw new Error((result.data && result.data.error) || "保存失败");
      }
      // Map temp ids back to real ids, in server order.
      var serverBoxes = result.data.boxes;
      var reordered = serverBoxes.map(function (saved) {
        // Preserve any unsaved name edits? Names are included in the payload,
        // so the server copy is authoritative.
        return { id: saved.id, name: saved.name, consented: !!saved.consented,
                 x0: saved.x0, y0: saved.y0, x1: saved.x1, y1: saved.y1 };
      });
      boxes = reordered;
      if (activeId !== null && activeId < 0) { activeId = null; }
      markDirty(false);
      renderAll();
      setStatus("已保存 " + boxes.length + " 个框。可以找裁框了。", "ok");
      if (saveButton) { saveButton.disabled = false; }
    }).catch(function (error) {
      setStatus("保存失败：" + error.message, "error");
      if (saveButton) { saveButton.disabled = false; }
    });
  }

  if (saveButton) { saveButton.addEventListener("click", save); }

  if (previewForm) {
    previewForm.addEventListener("submit", function (event) {
      if (dirty) {
        event.preventDefault();
        setStatus("还有未保存的框或授权改动，请先点“保存人物框与授权”。", "error");
      }
    });
  }

  if (img.complete) {
    applyZoom();
  } else {
    img.addEventListener("load", applyZoom);
  }
  renderAll();
})();
