(function () {
  "use strict";

  var form = document.getElementById("upload-form");
  var fileInput = document.getElementById("file-input");
  var fileNameInput = document.getElementById("file-name");
  var dropZone = document.getElementById("drop-zone");
  var selected = document.getElementById("selected-file");
  var uploadBtn = document.getElementById("upload-btn");
  var replaceWarning = document.getElementById("replace-warning");
  var progressWrap = document.getElementById("upload-progress-wrap");
  var progressBar = document.getElementById("upload-progress");
  var progressText = document.getElementById("upload-progress-text");
  var errorBox = document.getElementById("upload-error");
  var search = document.getElementById("search");
  var noMatches = document.getElementById("no-matches");
  var container = document.getElementById("library-results");

  var uploadInProgress = false;
  var replaceArmed = false;
  var replaceArmedFor = "";
  var replaceArmTimer = null;

  /* ------------------------------ search ------------------------------ */
  function applySearch() {
    if (!search) return;
    var q = search.value.trim().toLowerCase();
    var anyVisible = false;
    document.querySelectorAll(".file-item").forEach(function (item) {
      var show = !q || item.textContent.toLowerCase().indexOf(q) !== -1;
      item.hidden = !show;
      if (show) anyVisible = true;
    });
    if (noMatches) noMatches.hidden = anyVisible || !document.querySelector(".file-item");
  }
  if (search) search.addEventListener("input", applySearch);

  /* --------------------------- highlight ------------------------------ */
  function queueHighlight(fileId) {
    if (!fileId) return;
    try { sessionStorage.setItem("highlightFileId", fileId); } catch (_e) { /* ignore */ }
  }
  function consumeHighlight() {
    var fileId = null;
    try {
      fileId = sessionStorage.getItem("highlightFileId");
      if (fileId) sessionStorage.removeItem("highlightFileId");
    } catch (_e) { /* ignore */ }
    if (!fileId) return;
    var el = document.querySelector('[data-file-id="' + fileId + '"]');
    if (!el) return;
    el.classList.add("highlight");
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    setTimeout(function () { el.classList.remove("highlight"); }, 3000);
  }

  /* -------------------- inline rename (delegated) --------------------- */
  function closeRename(renameForm) {
    if (!renameForm) return;
    var article = renameForm.closest("[data-file-id]");
    renameForm.hidden = true;
    if (typeof renameForm.reset === "function") renameForm.reset();
    if (article) {
      var title = article.querySelector("[data-file-title]");
      if (title) title.hidden = false;
    }
  }
  function openRename(article) {
    if (!article) return;
    document.querySelectorAll("[data-rename-form]:not([hidden])").forEach(closeRename);
    var renameForm = article.querySelector("[data-rename-form]");
    var title = article.querySelector("[data-file-title]");
    var input = renameForm ? renameForm.querySelector('input[name="file_name"]') : null;
    if (!renameForm || !input) return;
    if (title) title.hidden = true;
    renameForm.hidden = false;
    input.focus();
    var dot = input.value.lastIndexOf(".");
    try { input.setSelectionRange(0, dot > 0 ? dot : input.value.length); } catch (_e) { /* ignore */ }
  }

  document.addEventListener("click", function (event) {
    var renameBtn = event.target.closest ? event.target.closest("[data-rename-btn]") : null;
    if (renameBtn) {
      openRename(renameBtn.closest("[data-file-id]"));
      return;
    }
    var cancelBtn = event.target.closest ? event.target.closest("[data-cancel-rename]") : null;
    if (cancelBtn) {
      closeRename(cancelBtn.closest("[data-rename-form]"));
    }
  });

  document.addEventListener("keydown", function (event) {
    var renameForm = event.target.closest ? event.target.closest("[data-rename-form]") : null;
    if (!renameForm) return;
    if (event.key === "Escape") {
      event.preventDefault();
      closeRename(renameForm);
    }
  });

  document.addEventListener("submit", function (event) {
    var submitted = event.target;
    if (submitted.classList && submitted.classList.contains("delete-form")) {
      if (!window.confirm("Delete this file permanently?")) event.preventDefault();
      return;
    }
    if (submitted.hasAttribute && submitted.hasAttribute("data-rename-form")) {
      var article = submitted.closest("[data-file-id]");
      if (article) queueHighlight(article.getAttribute("data-file-id"));
    }
  });

  /* ------------------------- upload selection ------------------------- */
  function currentFileName() {
    return form ? (form.getAttribute("data-current-file-name") || "") : "";
  }
  function selectionKey() {
    if (!fileInput || !fileInput.files || fileInput.files.length === 0) return "";
    var f = fileInput.files[0];
    return [f.name, f.size, f.lastModified || 0].join("|");
  }
  function disarmReplace() {
    replaceArmed = false;
    replaceArmedFor = "";
    if (replaceArmTimer) { clearTimeout(replaceArmTimer); replaceArmTimer = null; }
  }
  function updateReplaceUI() {
    if (!uploadBtn || !replaceWarning) return;
    var current = currentFileName();
    var hasSelection = !!(fileInput && fileInput.files && fileInput.files.length > 0);
    if (current && hasSelection) {
      replaceWarning.hidden = false;
      replaceWarning.textContent = replaceArmed
        ? "Click upload again to replace “" + current + "”. The current file will be deleted."
        : "Uploading will replace “" + current + "”.";
      uploadBtn.textContent = replaceArmed ? "Click again to replace" : "Replace my file";
      uploadBtn.classList.toggle("armed", replaceArmed);
    } else if (current) {
      replaceWarning.hidden = true;
      uploadBtn.textContent = "Replace my file";
      uploadBtn.classList.remove("armed");
    } else {
      replaceWarning.hidden = true;
      uploadBtn.textContent = "Upload";
      uploadBtn.classList.remove("armed");
    }
  }
  function describeSelection() {
    if (!selected || !fileInput) return;
    if (selectionKey() !== replaceArmedFor) disarmReplace();
    if (fileInput.files && fileInput.files.length > 0) {
      var f = fileInput.files[0];
      selected.textContent = f.name + " (" + Math.max(1, Math.round(f.size / 1024)) + " KB)";
    } else {
      selected.textContent = "Any file type and size.";
    }
    updateReplaceUI();
  }
  function assignFiles(fileList) {
    if (!fileInput || !fileList || fileList.length === 0) return false;
    try {
      fileInput.files = fileList;
    } catch (_e) {
      try {
        var dt = new DataTransfer();
        for (var i = 0; i < fileList.length; i++) dt.items.add(fileList[i]);
        fileInput.files = dt.files;
      } catch (_e2) {
        return false;
      }
    }
    describeSelection();
    return true;
  }
  if (fileInput) fileInput.addEventListener("change", describeSelection);

  if (dropZone && window.DataTransfer) {
    ["dragenter", "dragover"].forEach(function (name) {
      dropZone.addEventListener(name, function (e) {
        e.preventDefault();
        dropZone.classList.add("dragging");
      });
    });
    ["dragleave", "drop"].forEach(function (name) {
      dropZone.addEventListener(name, function (e) {
        e.preventDefault();
        dropZone.classList.remove("dragging");
      });
    });
    dropZone.addEventListener("drop", function (e) {
      if (e.dataTransfer.files.length > 0) assignFiles(e.dataTransfer.files);
    });
  }

  document.addEventListener("paste", function (event) {
    if (!event.clipboardData || !event.clipboardData.files || event.clipboardData.files.length === 0) return;
    var target = event.target;
    var tag = target && target.tagName ? target.tagName : "";
    var isEditable = target && (target.isContentEditable ||
      tag === "TEXTAREA" || tag === "SELECT" ||
      (tag === "INPUT" && target.type !== "file"));
    if (isEditable) return; // let text/details pasting work normally
    event.preventDefault();
    if (assignFiles(event.clipboardData.files) && fileNameInput) fileNameInput.focus();
  });

  /* ------------------------------ upload ------------------------------ */
  if (form) {
    updateReplaceUI();
    form.addEventListener("submit", function (event) {
      if (!fileInput.files || fileInput.files.length === 0) return; // let browser validation handle it

      var current = currentFileName();
      if (current && !replaceArmed) {
        event.preventDefault();
        replaceArmed = true;
        replaceArmedFor = selectionKey();
        updateReplaceUI();
        if (replaceArmTimer) clearTimeout(replaceArmTimer);
        replaceArmTimer = setTimeout(function () {
          disarmReplace();
          updateReplaceUI();
        }, 8000);
        return;
      }

      event.preventDefault();
      uploadInProgress = true;
      errorBox.hidden = true;
      progressWrap.hidden = false;
      progressBar.style.width = "0%";
      progressText.textContent = "0%";

      var xhr = new XMLHttpRequest();
      xhr.open("POST", form.action, true);
      xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
      xhr.upload.addEventListener("progress", function (e) {
        if (!e.lengthComputable) return;
        var pct = Math.round((e.loaded / e.total) * 100);
        progressBar.style.width = pct + "%";
        progressText.textContent = pct + "%";
      });
      xhr.addEventListener("load", function () {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            var data = JSON.parse(xhr.responseText);
            if (data && data.id) queueHighlight(data.id);
          } catch (_e) { /* ignore */ }
          window.location.reload();
          return;
        }
        uploadInProgress = false;
        var message = "Upload failed (" + xhr.status + ").";
        try {
          var errData = JSON.parse(xhr.responseText);
          if (errData && errData.error) message = errData.error;
        } catch (_ignored) { /* keep generic message */ }
        errorBox.textContent = message;
        errorBox.hidden = false;
        progressWrap.hidden = true;
      });
      xhr.addEventListener("error", function () {
        uploadInProgress = false;
        errorBox.textContent = "Upload failed: network error.";
        errorBox.hidden = false;
        progressWrap.hidden = true;
      });
      xhr.send(new FormData(form));
    });
  }

  /* ---------------------------- live updates -------------------------- */
  var currentVersion = container ? (container.dataset.version || "") : "";
  var polling = false;
  var updating = false;

  function isRenameOpen() {
    return !!document.querySelector("[data-rename-form]:not([hidden])");
  }
  function hasSelectedFile() {
    return !!(fileInput && fileInput.files && fileInput.files.length > 0);
  }
  function liveUpdateUnsafe() {
    return uploadInProgress || hasSelectedFile() || isRenameOpen();
  }

  function updateColumns(expectedVersion) {
    if (updating || !container) return Promise.resolve();
    updating = true;
    return fetch("/api/file-columns", {
      cache: "no-store",
      headers: { "Accept": "text/html" }
    }).then(function (response) {
      if (!response.ok) throw new Error("columns " + response.status);
      return response.text().then(function (html) {
        return { html: html, version: response.headers.get("X-Library-Version") || expectedVersion };
      });
    }).then(function (result) {
      if (liveUpdateUnsafe()) return; // re-checked at swap time; next poll retries
      var oldScroll = window.scrollY;
      container.innerHTML = result.html;
      currentVersion = result.version;
      container.dataset.version = result.version;
      applySearch();
      window.scrollTo(0, oldScroll);
    }).catch(function () {
      /* silent: next poll retries */
    }).finally(function () {
      updating = false;
    });
  }

  function checkForUpdates() {
    if (!container || document.hidden || polling || updating || liveUpdateUnsafe()) return;
    polling = true;
    fetch("/api/library-version", {
      cache: "no-store",
      headers: { "Accept": "application/json" }
    }).then(function (response) {
      if (!response.ok) throw new Error("version " + response.status);
      return response.json();
    }).then(function (data) {
      if (data && data.version && data.version !== currentVersion) {
        return updateColumns(data.version);
      }
    }).catch(function () {
      /* silent: next poll retries */
    }).finally(function () {
      polling = false;
    });
  }

  if (container) {
    setInterval(checkForUpdates, 4000);
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) checkForUpdates();
    });
    window.addEventListener("focus", checkForUpdates);
  }

  consumeHighlight();
})();
