/** Bar width for a 0..1 CPU fraction or a used/total pair - clamped, since Proxmox reports a
 * guest briefly above 100% of its allocation now and then. */
export function percent(part: number | null | undefined, whole: number | null | undefined = 1): number {
  if (part == null || !whole) return 0;
  return Math.min(100, Math.max(0, Math.round((part / whole) * 100)));
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  let value = bytes;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i++;
  }
  return `${value.toFixed(1)} ${units[i]}`;
}

/** "1.2 / 4 GB" - both numbers in the unit of the total, so the pair stays short enough for a
 * tile and the two values are directly comparable. */
export function formatMemPair(used: number, total: number): string {
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  let divisor = 1;
  while (total / divisor >= 1024 && i < units.length - 1) {
    divisor *= 1024;
    i++;
  }
  const fmt = (value: number) => {
    const scaled = value / divisor;
    return scaled >= 100 || Number.isInteger(scaled) ? scaled.toFixed(0) : scaled.toFixed(1);
  };
  return `${fmt(used)} / ${fmt(total)} ${units[i]}`;
}

/** Tabler's status-dot component takes a bg-{color} utility class. */
export function statusDotClass(status: string | boolean | null | undefined): string {
  if (status === 'running' || status === true) return 'bg-green';
  if (status === 'stopped' || status === false) return 'bg-red';
  return 'bg-secondary';
}

/** Returns an i18n key, not display text directly - callers pipe it through `translate` in the
 * template (e.g. `[title]="dotTitleKey | translate"`). */
export function statusDotTitleKey(status: boolean | null | undefined): string {
  if (status === null || status === undefined) return 'tile.statusUnknown';
  return status ? 'tile.online' : 'tile.offline';
}

/** Fallback avatar for a service/guest with no logo assigned - deterministic per name so a tile
 * doesn't change color on every poll refresh. */
const AVATAR_COLOR_CLASSES = [
  'bg-blue-lt', 'bg-azure-lt', 'bg-purple-lt', 'bg-pink-lt', 'bg-red-lt',
  'bg-orange-lt', 'bg-yellow-lt', 'bg-lime-lt', 'bg-green-lt', 'bg-teal-lt', 'bg-cyan-lt',
];

export function avatarColorClass(name: string): string {
  let hash = 0;
  for (let i = 0; i < name.length; i++) {
    hash = (hash * 31 + name.charCodeAt(i)) >>> 0;
  }
  return AVATAR_COLOR_CLASSES[hash % AVATAR_COLOR_CLASSES.length];
}

export function initials(name: string): string {
  return name.trim().charAt(0).toUpperCase() || '?';
}

/** "qemu" is the Proxmox API's internal guest type name - "VM" is what a user actually means. */
export function kindLabel(kind: string): string {
  return kind === 'qemu' ? 'VM' : kind.toUpperCase();
}
