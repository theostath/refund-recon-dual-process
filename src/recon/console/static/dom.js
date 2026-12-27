// Building elements, and bringing what is on the screen up to date without replacing it.

const SVG = "http://www.w3.org/2000/svg";

function add(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false || child === "") continue;
    node.append(child instanceof Node ? child : String(child));
  }
  return node;
}

function set(node, attributes) {
  for (const [name, value] of Object.entries(attributes ?? {})) {
    if (/^(on|style$)/i.test(name)) throw new Error(`${name} is not allowed here`);
    if (value === null || value === undefined || value === false) continue;
    node.setAttribute(name, value === true ? "" : String(value));
  }
}

/** An element. Children are elements or text, and text always stays text. */
export function h(name, attributes, ...children) {
  const [tag, ...classes] = name.split(".");
  const node = document.createElement(tag);
  if (classes.length) node.className = classes.join(" ");
  set(node, attributes);
  return add(node, children);
}

export function svg(tag, attributes, ...children) {
  const node = document.createElementNS(SVG, tag);
  set(node, attributes);
  return add(node, children);
}

const ICONS = {
  done: "M4 10.5l4 4 8-9",
  same: "M4 7.5h12M4 12.5h12",
  person: "M10 9.5a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM4 17c.4-3.300 2.800-5 6-5s5.600 1.700 6 5",
  clock: "M10 17a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM10 6v4.300l2.800 1.700",
  work: "M10 3a7 7 0 1 1-6.600 4.700M3 3.500v4.300h4.300",
  no: "M5 5l10 10M15 5L5 15",
  stop: "M10 17a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM5.200 5.200l9.600 9.600",
  care: "M10 3.500L2.800 16.300h14.400zM10 8.500v3.500M10 14.200v.1",
  break: "M11.500 2.500L5 11h4.500L8 17.500 15 9h-4.500z",
  arrow: "M4 10h12M11 5l5 5-5 5",
  back: "M16 10H4M9 5l-5 5 5 5",
  look: "M9 15A6 6 0 1 0 9 3a6 6 0 0 0 0 12zM13.300 13.300L17 17",
  book: "M4 4h9a3 3 0 0 1 3 3v9H7a3 3 0 0 1-3-3zM7.500 8h5M7.500 11.500h5",
  dash: "M5 10h10",
};

export function icon(name) {
  return svg(
    "svg",
    { class: "icon", viewBox: "0 0 20 20", "aria-hidden": "true", focusable: "false" },
    svg("path", { d: ICONS[name] }),
  );
}

/** A bar for a share between 0 and 1, with an optional mark at a threshold. */
export function bar(share, mark = null, kind = "") {
  const at = (value) => `${Math.round(Math.min(1, Math.max(0, value)) * 1000) / 10}%`;
  return svg(
    "svg",
    { class: `share ${kind}`, "aria-hidden": "true", focusable: "false" },
    svg("rect", { class: "share-all", width: "100%", height: "100%", rx: 2 }),
    svg("rect", { class: "share-part", width: at(share), height: "100%", rx: 2 }),
    mark === null ? null : svg("line", { class: "share-mark", x1: at(mark), x2: at(mark), y1: 0, y2: "100%" }),
  );
}

// Bringing a tree up to date. What a person typed, opened or focused belongs to the live nodes
// and is not in the new tree, so these are never copied over.
const KEPT = { INPUT: ["value", "checked"], TEXTAREA: ["value"], OPTION: ["selected"], DETAILS: ["open"] };

const keyOf = (node) => (node.nodeType === 1 ? node.getAttribute("data-key") : null);

function alike(a, b) {
  return (
    a.nodeType === b.nodeType &&
    a.nodeName === b.nodeName &&
    keyOf(a) === keyOf(b) &&
    (a.nodeType !== 1 || (a.id === b.id && a.getAttribute("name") === b.getAttribute("name")))
  );
}

function patch(live, next) {
  if (live.nodeType !== 1) {
    if (live.data !== next.data) live.data = next.data;
    return;
  }
  const kept = KEPT[live.nodeName] ?? [];
  for (const { name } of [...live.attributes]) {
    if (!kept.includes(name) && !next.hasAttribute(name)) live.removeAttribute(name);
  }
  for (const { name, value } of [...next.attributes]) {
    if (!kept.includes(name) && live.getAttribute(name) !== value) live.setAttribute(name, value);
  }
  patchChildren(live, next);
}

function patchChildren(live, next) {
  const free = new Set(live.childNodes);
  const pairs = [...next.childNodes].map((node) => {
    for (const old of free) {
      if (alike(old, node)) {
        free.delete(old);
        return [old, node];
      }
    }
    return [null, node];
  });
  for (const old of free) old.remove();
  let place = live.firstChild;
  for (const [old, node] of pairs) {
    if (old === null) {
      live.insertBefore(node, place);
      continue;
    }
    if (old === place) place = place.nextSibling;
    else live.insertBefore(old, place);
    patch(old, node);
  }
}

/** Show this content in a place of the page, keeping every live element that is still wanted. */
export function show(place, ...content) {
  const next = place.cloneNode(false);
  add(next, content);
  const focused = document.activeElement;
  patchChildren(place, next);
  if (focused && focused !== document.activeElement && focused.isConnected) {
    focused.focus({ preventScroll: true });
  }
}
