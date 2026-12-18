import { rememberNote, resumeNote } from "../src/workspace/reading";
import { expect, it, vi } from "vitest";
import { visibleFiles } from "../src/workspace/tree";
import { cropAvatar } from "../src/workspace/profile";
it("preserves paths for identical names and expands matches under collapsed folders", () => {
  const files = [
    "技术/前端/笔记.md",
    "技术/前端/图谱.md",
    "生活/笔记.md",
    "README.md",
  ];
  const collapsed = new Set(["技术"]);
  expect(visibleFiles(files, collapsed, "").map((x) => x.path)).toEqual([
    "技术",
    "生活",
    "生活/笔记.md",
    "README.md",
  ]);
  expect(
    visibleFiles(files, collapsed, "笔记")
      .filter((x) => !x.folder)
      .map((x) => x.path),
  ).toEqual([files[0], files[2]]);
  expect(
    visibleFiles(files, new Set(), "").filter((x) => x.folder),
  ).toHaveLength(3);
});
it("rejects unsupported images and large files before decoding", async () => {
  for (const file of [
    { type: "image/svg+xml", size: 24 },
    { type: "image/png", size: 5242881 },
  ]) {
    await expect(cropAvatar(file as File)).rejects.toThrow("5 MB");
  }
});

it("restores only a still visible note in the same account and project", () => {
  const map = new Map<string, string>();
  vi.stubGlobal("sessionStorage", {
    getItem: (k: string) => map.get(k),
    setItem: (k: string, v: string) => map.set(k, v),
  });
  try {
    const nodes = [{ path: "a.md" }, { path: "b.md" }];
    rememberNote("a", "one", "b.md");
    expect(resumeNote("a", "one", nodes)).toBe(nodes[1]);
    expect(resumeNote("b", "one", nodes)).toBe(nodes[0]);
    expect(resumeNote("a", "two", nodes)).toBe(nodes[0]);
    expect(resumeNote("a", "one", nodes.slice(0, 1))).toBe(nodes[0]);
  } finally {
    vi.unstubAllGlobals();
  }
});
