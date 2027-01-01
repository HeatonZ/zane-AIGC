/**
 * Shared helper for manifest version assertions.
 *
 * These tests used to hardcode an exact manifest version ("3.12.0"), so every
 * unrelated version bump broke them. They really mean "this rename/retirement
 * shipped in at least this version", so assert a floor instead.
 */

/**
 * True when `version` is >= `floor` by semver numeric comparison.
 *
 * Deliberately numeric and prerelease-agnostic: we only need "3.12.2 >= 3.12.0".
 * A malformed version returns false so a broken manifest fails the assertion
 * instead of silently passing.
 */
export function versionAtLeast(version, floor) {
  const parse = (value) => {
    if (typeof value !== "string") return null;
    const match = /^(\d+)\.(\d+)\.(\d+)/.exec(value.trim());
    return match ? [Number(match[1]), Number(match[2]), Number(match[3])] : null;
  };
  const actual = parse(version);
  const base = parse(floor);
  if (!actual || !base) return false;
  for (let i = 0; i < 3; i += 1) {
    if (actual[i] > base[i]) return true;
    if (actual[i] < base[i]) return false;
  }
  return true;
}
