// Comportaments comuns de totes les pàgines (sense dependències)

// Botons de família: filtren les publicacions de la llista sense recarregar. «Tots» lleva el filtre.
document.addEventListener("click", function (e) {
  const b = e.target.closest(".fams button[data-fam]");
  if (!b) return;
  const bar = b.closest(".fams");
  const scope = bar.closest(".fam-scope") || document;
  const fam = b.dataset.fam;
  bar.querySelectorAll("button[data-fam]").forEach(function (x) {
    x.classList.toggle("on", x === b);
    x.setAttribute("aria-pressed", x === b ? "true" : "false");
  });
  scope.querySelectorAll(".item[data-fam]").forEach(function (it) {
    it.hidden = !!fam && it.dataset.fam !== fam;
  });
  // amaga els blocs (àmbit, òrgan, correu) que s'han quedat buits
  scope.querySelectorAll(".fam-box").forEach(function (box) {
    box.hidden = !!fam && !box.querySelector(".item[data-fam]:not([hidden])");
  });
});

// Botó per a tornar a dalt: apareix quan ja s'ha baixat una pantalla
document.addEventListener("DOMContentLoaded", function () {
  const btn = document.getElementById("totop");
  if (!btn) return;
  const update = function () { btn.hidden = window.scrollY < window.innerHeight * 0.8; };
  window.addEventListener("scroll", update, { passive: true });
  btn.addEventListener("click", function () {
    const smooth = !matchMedia("(prefers-reduced-motion: reduce)").matches;
    window.scrollTo({ top: 0, behavior: smooth ? "smooth" : "auto" });
  });
  update();
});

// Menú «Més» de la barra inferior: es tanca en tocar fora, en triar una opció o amb Escape
document.addEventListener("click", function (e) {
  const open = document.querySelector(".tabbar details.more[open]");
  if (open && !open.querySelector("summary").contains(e.target) && !e.target.closest(".sheet button")) {
    if (!open.contains(e.target) || e.target.closest(".sheet a")) open.removeAttribute("open");
  }
});
document.addEventListener("keydown", function (e) {
  if (e.key !== "Escape") return;
  const open = document.querySelector(".tabbar details.more[open]");
  if (open) { open.removeAttribute("open"); open.querySelector("summary").focus(); }
});

// Aplicació instal·lable (PWA): el service worker només funciona amb HTTPS o en localhost
if ("serviceWorker" in navigator && window.isSecureContext) {
  window.addEventListener("load", function () {
    navigator.serviceWorker.register("/sw.js").catch(function () { /* sense service worker l'aplicació funciona igual */ });
  });
}

// Títols retallats a dues línies (DOGV): «més» només apareix si de veritat no hi cap
function markClamps(root) {
  root.querySelectorAll(".clamp + .more-t").forEach(function (b) {
    const t = b.previousElementSibling;
    b.hidden = !t.classList.contains("open") && t.scrollHeight <= t.clientHeight + 1;
  });
}
document.addEventListener("DOMContentLoaded", function () { markClamps(document); });
document.addEventListener("htmx:afterSwap", function (e) { markClamps(e.target); });
let clampTimer;
window.addEventListener("resize", function () { clearTimeout(clampTimer); clampTimer = setTimeout(function () { markClamps(document); }, 150); });
document.addEventListener("click", function (e) {
  const b = e.target.closest(".more-t");
  if (!b) return;
  const t = b.previousElementSibling;
  const open = t.classList.toggle("open");
  if (!b.dataset.mes) b.dataset.mes = b.textContent;
  b.textContent = open ? b.dataset.menys : b.dataset.mes;
  b.setAttribute("aria-expanded", open ? "true" : "false");
});

// Sense JavaScript en línia (la CSP no ho permet): les accions dels atributs data-* es fan ací
document.addEventListener("submit", function (e) {
  const f = e.target;
  if (f.dataset.confirm !== undefined && !confirm(f.dataset.confirm)) { e.preventDefault(); return; }
  if (f.hasAttribute("data-periode-mesos")) {          // Dades: «Últims N mesos»
    const n = parseInt(f.n.value, 10);
    if (!(n > 0)) { e.preventDefault(); return; }
    f.periode.value = n + "m";
    f.n.disabled = true;
  }
}, true);
document.addEventListener("change", function (e) {
  if (e.target.hasAttribute && e.target.hasAttribute("data-autosubmit")) e.target.form.submit();
});
document.addEventListener("click", function (e) {
  if (e.target.closest && e.target.closest("[data-reload]")) location.reload();
});

// Editor de filtres: grups de pastilles (caselles) amb comptador i «Netejar».
// La vista prèvia només es refresca quan canvia una casella o s'escriu, no en perdre el focus,
// perquè el refresc no s'emporte el clic en «Seguir» de la mateixa vista prèvia.
function updatePills(group) {
  const n = group.querySelectorAll("input[type=checkbox]:checked").length;
  const out = group.querySelector("[data-pills-n]");
  const clear = group.querySelector("[data-pills-clear]");
  if (out) out.textContent = n === 1 ? out.dataset.tplOne : n ? out.dataset.tpl.replace("N", n) : "";
  if (clear) clear.hidden = !n;
}
document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll("[data-pills]").forEach(updatePills);
});
document.addEventListener("change", function (e) {
  const box = e.target;
  if (!(box instanceof HTMLInputElement) || box.type !== "checkbox") return;
  const group = box.closest("[data-pills]");
  if (group) updatePills(group);
  const form = box.closest("#ff");
  if (form) form.dispatchEvent(new Event("refresh-preview", { bubbles: true }));
});
document.addEventListener("click", function (e) {
  const b = e.target.closest("[data-pills-clear]");
  if (!b) return;
  const group = b.closest("[data-pills]");
  group.querySelectorAll("input[type=checkbox]:checked").forEach(function (x) { x.checked = false; });
  updatePills(group);
  const form = group.closest("#ff");
  if (form) form.dispatchEvent(new Event("refresh-preview", { bubbles: true }));
});
