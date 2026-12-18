export type Entry = {
  name: string;
  path: string;
  depth: number;
  folder: boolean;
};
export function visibleFiles(
  paths: string[],
  collapsed: Set<string>,
  query: string,
) {
  const rows: Entry[] = [];
  const branches = new Set<string>();
  for (const path of paths) {
    if (!path.toLowerCase().includes(query.trim().toLowerCase())) continue;
    const parts = path.split("/");
    let prefix = "";
    for (const [depth, name] of parts.entries()) {
      prefix = prefix ? prefix + "/" + name : name;
      const folder = depth < parts.length - 1;
      if (!folder || !branches.has(prefix))
        rows.push({
          name: folder ? name : name.replace(/\.md$/i, ""),
          path: prefix,
          depth,
          folder,
        });
      if (folder) branches.add(prefix);
      if (folder && !query && collapsed.has(prefix)) break;
    }
  }
  return rows;
}
