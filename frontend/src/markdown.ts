import { marked } from "marked";
import DOMPurify from "dompurify";
import type { GraphNode } from "./api/contracts";

export function renderNote(
  content: string,
  nodes: GraphNode[],
  open: (path: string) => void,
) {
  const fragment = DOMPurify.sanitize(marked.parse(content, { async: false }), {
    USE_PROFILES: { html: true },
    RETURN_DOM_FRAGMENT: true,
  });
  const targets = new Map<string, string>();
  for (const node of nodes) targets.set(node.title.toLowerCase(), node.path);
  for (const node of nodes)
    targets.set(node.path.replace(/\.md$/i, "").toLowerCase(), node.path);
  if (!fragment) return document.createDocumentFragment();
  const walker = document.createTreeWalker(fragment, NodeFilter.SHOW_TEXT);
  const texts: Text[] = [];
  while (walker.nextNode()) {
    const el = walker.currentNode as Text;
    if (el.data.includes("[[") && !el.parentElement?.closest("a,pre,code"))
      texts.push(el);
  }
  for (const text of texts) {
    const parts = document.createDocumentFragment();
    let start = 0;
    for (const match of text.data.matchAll(
      /\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]/g,
    )) {
      const path = targets.get(
        match[1].trim().replace(/\.md$/i, "").toLowerCase(),
      );
      if (!path) continue;
      parts.append(text.data.slice(start, match.index));
      const link = document.createElement("a");
      link.href = "#";
      link.textContent = match[2] || match[1];
      link.title = path;
      link.onclick = (event) => {
        event.preventDefault();
        open(path);
      };
      parts.append(link);
      start = match.index! + match[0].length;
    }
    parts.append(text.data.slice(start));
    text.replaceWith(parts);
  }
  return fragment;
}
