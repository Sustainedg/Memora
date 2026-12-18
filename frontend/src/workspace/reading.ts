export function rememberNote(account: string, project: string, path: string) {
  sessionStorage.setItem(
    "readingPosition",
    JSON.stringify([account, project, path]),
  );
}

// Only select a path already present in the authorized project's graph.
export function resumeNote<T extends { path: string }>(
  account: string,
  project: string,
  nodes: T[],
) {
  const saved = sessionStorage.getItem("readingPosition");
  if (!saved) return nodes[0];
  try {
    const position: unknown = JSON.parse(saved);
    if (
      Array.isArray(position) &&
      position[0] === account &&
      position[1] === project
    ) {
      return nodes.find((node) => node.path === position[2]) ?? nodes[0];
    }
  } catch {
    sessionStorage.removeItem("readingPosition");
  }
  return nodes[0];
}
