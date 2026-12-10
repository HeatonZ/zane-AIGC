/** Browser copy of local-media path detection & DFS indexing (mirrors backend media indexing). */
export const MAX_LOCAL_MEDIA_VALUE_LENGTH = 1024;

const MEDIA_EXTENSION = /\.(?:avif|bmp|gif|jpe?g|png|svg|tiff?|webp|m4v|mkv|mov|mp4|mpeg|mpg|webm|aac|aiff?|flac|m4a|mp3|oga|ogg|opus|wav)$/i;

export function isLocalMediaPath(value: unknown): value is string {
  if (typeof value !== "string") return false;
  const text = value.trim();
  if (!text || text.length > MAX_LOCAL_MEDIA_VALUE_LENGTH) return false;
  if (/[\0\r\n]/.test(text)) return false;
  if (/^[a-z]:[\\/]/i.test(text)) return MEDIA_EXTENSION.test(text);
  if (text.startsWith("\\\\")) return MEDIA_EXTENSION.test(text);
  if (!text.startsWith("/")) return false;
  if (text.startsWith("/api/") || text.startsWith("//")) return false;
  return MEDIA_EXTENSION.test(text);
}

export function collectLocalMediaPaths(value: unknown): string[] {
  const found: string[] = [];
  const seen = new Set<string>();
  const visit = (candidate: unknown) => {
    if (isLocalMediaPath(candidate)) {
      const key = candidate.trim();
      if (!seen.has(key)) {
        seen.add(key);
        found.push(key);
      }
      return;
    }
    if (Array.isArray(candidate)) {
      candidate.forEach(visit);
      return;
    }
    if (candidate && typeof candidate === "object") {
      for (const nested of Object.values(candidate)) visit(nested);
    }
  };
  visit(value);
  return found;
}
