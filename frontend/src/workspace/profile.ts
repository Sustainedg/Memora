import type { InjectionKey } from "vue";
import { useResource } from "../api/resource";
export type AccountProfile = {
  display_name: string;
  bio: string;
  avatar_rgba: string;
  version: number;
};
export const profileKey: InjectionKey<
  ReturnType<typeof useResource<AccountProfile>>
> = Symbol("profile");
export const avatarSize = 96;

export async function cropAvatar(file: File) {
  if (
    !["image/jpeg", "image/png", "image/webp"].includes(file.type) ||
    file.size > 5 * 1024 * 1024
  )
    throw Error("请选择 5 MB 以内的 JPG、PNG 或 WebP 图片");
  const bitmap = await createImageBitmap(file);
  try {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = avatarSize;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw Error("无法处理图片");
    const side = Math.min(bitmap.width, bitmap.height);
    ctx.drawImage(
      bitmap,
      (bitmap.width - side) / 2,
      (bitmap.height - side) / 2,
      side,
      side,
      0,
      0,
      avatarSize,
      avatarSize,
    );
    const bytes = ctx.getImageData(0, 0, avatarSize, avatarSize).data;
    let binary = "";
    for (const byte of bytes) binary += String.fromCharCode(byte);
    return btoa(binary);
  } finally {
    bitmap.close();
  }
}
