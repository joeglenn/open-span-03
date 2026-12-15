// TaskBoard: tiny self-contained app recorded for the screen demo clip (demos/record-screen).
// Every click is logged (performance.now(), x/y, target, target box) in
// window.__clicks. A black->white "sync flash" at load lets the recorder map
// page time to video time: window.__sync.white is the page time of the first
// animation frame painted white.
"use strict";

window.__clicks = [];
window.__sync = { black: null, white: null, done: null };

function describe(el) {
  const t = el.closest("button, input, select, label, li, a") || el;
  const id = t.id ? "#" + t.id : "";
  let text = (t.innerText || t.value || t.placeholder || "").trim().slice(0, 40);
  if (t.type === "checkbox") {
    const owner = t.closest("li, label");
    text = owner ? owner.innerText.replace("Delete", "").trim().slice(0, 40) : "";
  }
  return { tag: t.tagName.toLowerCase(), id: id, text: text, el: t };
}

document.addEventListener("click", (ev) => {
  const d = describe(ev.target);
  const r = d.el.getBoundingClientRect();
  window.__clicks.push({
    t_page_ms: ev.timeStamp,
    x: ev.clientX, y: ev.clientY,
    target: d.tag + d.id + (d.text ? " '" + d.text + "'" : ""),
    box: [r.left, r.top, r.right, r.bottom],
    vw: window.innerWidth, vh: window.innerHeight,
  });
  const n = document.getElementById("click-count");
  n.textContent = String(window.__clicks.length);
  const rip = document.createElement("div");
  rip.className = "ripple";
  rip.style.left = ev.clientX + "px";
  rip.style.top = ev.clientY + "px";
  document.body.appendChild(rip);
  setTimeout(() => rip.remove(), 400);
}, true);

// ---- fake cursor (headless recordings do not show the real one) ----
const cursor = document.createElement("div");
cursor.id = "cursor";
document.body.appendChild(cursor);
document.addEventListener("mousemove", (ev) => {
  cursor.style.left = ev.clientX + "px";
  cursor.style.top = ev.clientY + "px";
}, true);

// ---- frame timecode: 24 cells at the bottom-left encode performance.now()
// in 10 ms units (bit 23 first; black = 1), so a frame of the recording can be tied to the
// page time it shows. ----
const CODE_BITS = 24;
const codeCells = [];
const codeBar = document.createElement("div");
codeBar.id = "timecode";
for (let i = 0; i < CODE_BITS; i++) {
  const cell = document.createElement("div");
  codeBar.appendChild(cell);
  codeCells.push(cell);
}
document.body.appendChild(codeBar);
function paintCode(now) {
  const v = Math.floor(now / 10);
  for (let i = 0; i < CODE_BITS; i++) {
    const bit = (v >> (CODE_BITS - 1 - i)) & 1;
    codeCells[i].style.background = bit ? "#000" : "#fff";
  }
  requestAnimationFrame(paintCode);
}
requestAnimationFrame(paintCode);

// ---- sync flash: 500 ms black, 500 ms white, then the app ----
const sync = document.getElementById("sync");
requestAnimationFrame((t0) => {
  window.__sync.black = t0;
  setTimeout(() => {
    sync.className = "sync-white";
    requestAnimationFrame((t1) => { window.__sync.white = t1; });
    setTimeout(() => {
      sync.remove();
      window.__sync.done = performance.now();
    }, 500);
  }, 500);
});

// ---- app state ----
let tasks = [
  { title: "Water the tomatoes", pri: "normal", done: false },
  { title: "Call the plumber", pri: "high", done: false },
  { title: "Buy light bulbs", pri: "low", done: true },
];

function render() {
  const q = document.getElementById("search").value.toLowerCase();
  const ul = document.getElementById("tasks");
  ul.innerHTML = "";
  tasks.forEach((t, i) => {
    if (q && !t.title.toLowerCase().includes(q)) return;
    const li = document.createElement("li");
    li.className = t.pri + (t.done ? " done" : "");
    li.id = "task-" + i;
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = t.done;
    cb.id = "task-check-" + i;
    cb.addEventListener("change", () => { t.done = cb.checked; render(); });
    const span = document.createElement("span");
    span.textContent = t.title;
    const del = document.createElement("button");
    del.textContent = "Delete";
    del.id = "task-del-" + i;
    del.addEventListener("click", () => { tasks.splice(i, 1); render(); });
    li.append(cb, span, del);
    ul.appendChild(li);
  });
}

function show(view) {
  document.querySelectorAll(".view").forEach((v) => v.classList.add("hidden"));
  document.getElementById("view-" + view).classList.remove("hidden");
  document.querySelectorAll(".nav").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
}

document.querySelectorAll(".nav").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));
document.getElementById("search").addEventListener("input", render);
document.getElementById("btn-new").addEventListener("click", () => {
  document.getElementById("task-title").value = "";
  document.getElementById("modal").classList.remove("hidden");
});
document.getElementById("btn-cancel").addEventListener("click", () => document.getElementById("modal").classList.add("hidden"));
document.getElementById("btn-save").addEventListener("click", () => {
  const title = document.getElementById("task-title").value.trim() || "Untitled";
  tasks.push({ title: title, pri: document.getElementById("task-priority").value, done: false });
  document.getElementById("modal").classList.add("hidden");
  show("inbox");
  render();
});
document.querySelectorAll(".card").forEach((c) => c.addEventListener("click", () => {
  document.querySelectorAll(".card").forEach((x) => x.classList.toggle("active", x === c));
  document.getElementById("proj-detail").textContent = c.textContent + ": " + (2 + c.textContent.length % 5) + " open tasks";
}));
document.getElementById("set-dark").addEventListener("change", (e) => document.body.classList.toggle("dark", e.target.checked));
document.getElementById("set-compact").addEventListener("change", (e) => document.body.classList.toggle("compact", e.target.checked));
document.getElementById("btn-reset").addEventListener("click", () => { tasks = []; render(); });

show("inbox");
render();
