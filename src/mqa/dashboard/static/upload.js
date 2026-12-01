// Drag-and-drop APK upload with a progress bar. Works on any <form class="upload-form"> that contains
// a .drop zone and an <input type=file name=file>. Without JavaScript the form still submits normally.
(function () {
  const fmt = (n) => n >= 1e6 ? (n / 1e6).toFixed(1) + " MB" : Math.round(n / 1e3) + " KB";
  function hint(name) {
    const low = name.toLowerCase();
    if (low.endsWith(".apk")) return "";
    if (low.endsWith(".aab")) return "This is an .aab (App Bundle). Only the Play Store installs those: build an APK instead (flutter build apk --release, or Android Studio > Build > Build APK(s)).";
    if (/\.(xapk|apks|apkm)$/.test(low)) return "Split APK packages are not supported: upload one universal .apk file.";
    return "Choose an .apk file.";
  }
  document.querySelectorAll("form.upload-form").forEach((form) => {
    const input = form.querySelector("input[type=file]");
    const drop = form.querySelector(".drop");
    const label = form.querySelector(".drop-file");
    const msg = form.querySelector(".upload-msg");
    const bar = form.querySelector(".bar > span");
    const button = form.querySelector("button[type=submit]");
    const show = () => {
      const f = input.files[0];
      if (!f) { label.textContent = "No file chosen"; msg.textContent = ""; return; }
      label.textContent = `${f.name} · ${fmt(f.size)}`;
      msg.textContent = hint(f.name);
      msg.className = "upload-msg" + (msg.textContent ? " bad" : "");
    };
    input.addEventListener("change", show);
    drop.addEventListener("click", (e) => { if (e.target !== input) input.click(); });
    ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
    ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
    drop.addEventListener("drop", (e) => { if (e.dataTransfer.files.length) { input.files = e.dataTransfer.files; show(); } });
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const f = input.files[0];
      if (!f) { msg.textContent = "Choose or drop an .apk file first."; msg.className = "upload-msg bad"; return; }
      if (hint(f.name)) { show(); return; }
      const xhr = new XMLHttpRequest();
      xhr.open("POST", form.action);
      xhr.upload.onprogress = (p) => {
        if (!p.lengthComputable) return;
        const pct = Math.round(100 * p.loaded / p.total);
        bar.style.width = pct + "%";
        msg.className = "upload-msg";
        msg.textContent = pct < 100 ? `Uploading… ${pct}%` : "Reading the APK…";
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 400) { window.location = xhr.responseURL || window.location.href; }
        else { msg.className = "upload-msg bad"; msg.textContent = `Upload failed (HTTP ${xhr.status}).`; button.disabled = false; }
      };
      xhr.onerror = () => { msg.className = "upload-msg bad"; msg.textContent = "Upload failed: the dashboard is not reachable. Is `mqa dashboard` still running?"; button.disabled = false; };
      button.disabled = true;
      form.querySelector(".bar").hidden = false;
      xhr.send(new FormData(form));
    });
  });
})();
