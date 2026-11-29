import {
  CdkDrag,
  CdkDragDrop,
  CdkDragHandle,
  CdkDropList,
  CdkDropListGroup,
  moveItemInArray,
  transferArrayItem,
} from '@angular/cdk/drag-drop';
import {
  Component,
  ElementRef,
  HostListener,
  OnDestroy,
  OnInit,
  computed,
  effect,
  inject,
  signal,
  viewChild,
} from '@angular/core';
import { FormsModule } from '@angular/forms';
import { TranslatePipe, TranslateService } from '@ngx-translate/core';

import { AdminService } from '../../core/admin.service';
import { AuthService } from '../../core/auth.service';
import { DashboardService } from '../../core/dashboard.service';
import { DashboardWsService } from '../../core/dashboard-ws.service';
import { formatBytes, percent } from '../../core/format';
import { DashboardResponse, DashboardSection, Tile, TileSize } from '../../core/models';
import { ToastService } from '../../core/toast.service';
import { SearchBar } from '../../search/search-bar';
import { CustomCard } from './custom-card';
import { DockerCard } from './docker-card';
import { InfraCard } from './infra-card';
import { ServiceCard } from './service-card';

const TILE_COLUMN_CLASSES: Record<TileSize, string> = {
  small: 'col-6 col-md-3 col-xl-2',
  medium: 'col-sm-6 col-lg-4 col-xl-3',
  large: 'col-sm-12 col-lg-6 col-xl-4',
};

function isRealSourceError(message: string | null | undefined): message is string {
  return !!message && !message.endsWith('not configured') && message !== 'not polled yet';
}

interface SummaryCell {
  name: string;
  /** ok = up, bad = a service that should answer but doesn't, idle = a guest that is switched
   * off (usually on purpose), none = nothing to report (a plain link). */
  state: 'ok' | 'bad' | 'idle' | 'none';
}

interface Summary {
  servicesOnline: number;
  servicesTotal: number;
  guestsRunning: number;
  guestsTotal: number;
  nodes: number;
  cpuPercent: number | null;
  ramPercent: number | null;
  ramUsed: string;
  ramTotal: string;
  cells: SummaryCell[];
  offline: string[];
  stopped: string[];
}

const RING_CIRCUMFERENCE = 2 * Math.PI * 40;

/** Everything in the summary is derived from the tiles this user's dashboard actually shows -
 * the same data the grid below renders, so the two can never disagree, and a user on a curated
 * dashboard isn't shown totals for services they aren't meant to see. */
function summarize(sections: DashboardSection[]): Summary | null {
  const tiles = sections.flatMap((s) => s.tiles);
  if (tiles.length === 0) return null;

  const cells: SummaryCell[] = [];
  const offline: string[] = [];
  const stopped: string[] = [];
  const guests: Array<{ node: string; status: string; cpu: number | null; mem: number | null; maxmem: number | null }> = [];
  let servicesOnline = 0;
  let servicesTotal = 0;

  for (const tile of tiles) {
    if (tile.type === 'service') {
      if (tile.vm) guests.push(tile.vm);
      if (tile.online === null || tile.online === undefined) {
        cells.push({ name: tile.name, state: 'none' });
        continue;
      }
      servicesTotal++;
      if (tile.online) servicesOnline++;
      else offline.push(tile.name);
      cells.push({ name: tile.name, state: tile.online ? 'ok' : 'bad' });
    } else if (tile.type === 'docker_host') {
      continue; // its containers are listed on the tile; it has no state of its own
    } else if (tile.type === 'infrastructure') {
      guests.push(tile);
      cells.push({ name: tile.name, state: tile.status === 'running' ? 'ok' : 'idle' });
    } else {
      cells.push({ name: tile.name, state: 'none' });
    }
  }
  for (const tile of tiles) {
    const guest = tile.type === 'service' ? tile.vm : tile.type === 'infrastructure' ? tile : null;
    if (guest && guest.status !== 'running') stopped.push(guest.name);
  }

  const running = guests.filter((g) => g.status === 'running');
  const withCpu = running.filter((g) => g.cpu != null);
  const withMem = running.filter((g) => g.mem != null && !!g.maxmem);
  const mem = withMem.reduce((sum, g) => sum + (g.mem ?? 0), 0);
  const maxmem = withMem.reduce((sum, g) => sum + (g.maxmem ?? 0), 0);

  return {
    servicesOnline,
    servicesTotal,
    guestsRunning: running.length,
    guestsTotal: guests.length,
    nodes: new Set(running.map((g) => g.node)).size,
    cpuPercent: withCpu.length
      ? percent(withCpu.reduce((sum, g) => sum + (g.cpu ?? 0), 0) / withCpu.length)
      : null,
    ramPercent: maxmem ? percent(mem, maxmem) : null,
    ramUsed: formatBytes(mem),
    ramTotal: formatBytes(maxmem),
    cells,
    offline,
    stopped: [...new Set(stopped)],
  };
}

function tileMatches(tile: Tile, query: string): boolean {
  const haystack: Array<string | number | null | undefined> = [tile.name];
  if (tile.type === 'service') {
    haystack.push(...tile.domain_names, tile.forward_host, tile.vm?.name, tile.vm?.node, tile.vm?.vmid);
    haystack.push(tile.container?.name, ...(tile.containers ?? []).map((c) => c.name));
  } else if (tile.type === 'infrastructure') {
    haystack.push(tile.node, tile.vmid, ...(tile.ip_addresses ?? []));
    haystack.push(...(tile.containers ?? []).map((c) => c.name));
  } else if (tile.type === 'docker_host') {
    haystack.push(tile.host, ...tile.containers.map((c) => c.name));
  } else {
    haystack.push(tile.href);
  }
  return haystack.some((value) => value != null && String(value).toLowerCase().includes(query));
}

@Component({
  selector: 'app-dashboard-page',
  imports: [
    ServiceCard,
    InfraCard,
    CustomCard,
    DockerCard,
    FormsModule,
    CdkDropList,
    CdkDropListGroup,
    CdkDrag,
    CdkDragHandle,
    TranslatePipe,
    SearchBar,
  ],
  templateUrl: './dashboard.html',
  styleUrl: './dashboard.scss',
})
export class DashboardPage implements OnInit, OnDestroy {
  private readonly dashboardService = inject(DashboardService);
  private readonly adminService = inject(AdminService);
  private readonly translate = inject(TranslateService);
  private readonly toast = inject(ToastService);
  protected readonly ws = inject(DashboardWsService);
  protected readonly auth = inject(AuthService);

  private fallbackTimer: ReturnType<typeof setTimeout> | undefined;
  private destroyed = false;
  // Edge-triggered: a toast fires once when a source's error message first appears or changes,
  // never again for the same still-ongoing failure (every poll would otherwise spam a new toast
  // for as long as e.g. Proxmox stays unreachable). Tracked separately from `hasLoadError` below,
  // which is about the frontend's own request to the backend rather than a data source.
  private lastNpmError: string | null = null;
  private lastProxmoxError: string | null = null;
  private hasLoadError = false;

  readonly data = signal<DashboardResponse | null>(null);
  readonly editMode = signal(false);
  readonly savingEdit = signal(false);

  /** Quick filter over the tiles already on screen (not the web search next to it). */
  readonly filter = signal('');
  private readonly filterInput = viewChild<ElementRef<HTMLInputElement>>('filterInput');

  /** What the template renders. While editing - or with no filter typed - these are the very
   * same section/tile arrays held in `data`, which onTileDrop() relies on to recognise which
   * section a tile was dropped into. Only an active filter produces narrowed copies. */
  readonly sections = computed<DashboardSection[]>(() => {
    const all = this.data()?.sections ?? [];
    const query = this.filter().trim().toLowerCase();
    // sections that aren't made of dashboard items can't be rearranged - out of the way while editing
    if (this.editMode()) return all.filter((s) => !s.readonly);
    if (!query) return all;
    return all
      .map((section) => ({ ...section, tiles: section.tiles.filter((t) => tileMatches(t, query)) }))
      .filter((section) => section.tiles.length > 0);
  });

  readonly summary = computed(() => summarize(this.data()?.sections ?? []));
  /** Jump targets under the summary - only sections that currently have something in them. */
  readonly chipSections = computed(() => (this.data()?.sections ?? []).filter((s) => s.tiles.length > 0));

  readonly isFiltering = computed(() => !!this.filter().trim() && !this.editMode());
  readonly isEmpty = computed(() => {
    const d = this.data();
    return !!d && d.sections.every((s) => s.tiles.length === 0);
  });
  /** A source that is failing right now - shown for as long as it lasts, unlike the one-off
   * toast, so stale numbers are never mistaken for live ones. */
  readonly sourceProblems = computed(() => {
    const errors = this.data()?.errors;
    if (!errors) return [];
    return [
      { label: 'NPM', message: errors.npm },
      { label: 'Proxmox', message: errors.proxmox },
      { label: 'Portainer', message: errors.portainer },
      { label: 'Arcane', message: errors.arcane },
    ].filter((s): s is { label: string; message: string } => isRealSourceError(s.message));
  });

  newCategoryName = '';

  constructor() {
    // live push from the server (see app.main's DashboardConnectionManager) - applied straight
    // onto `data` unless we're mid-edit, same rule the old polling loop used to avoid clobbering
    // an in-progress drag/rename with a stale-relative-to-it server snapshot.
    effect(() => {
      const pushed = this.ws.data();
      if (pushed && !this.editMode()) {
        this.data.set(pushed);
        this.hasLoadError = false;
      }
    });

    effect(() => {
      const d = this.data();
      if (!d) return;
      this.toastOnSourceErrorChange('NPM', d.errors.npm, () => this.lastNpmError, (v) => (this.lastNpmError = v));
      this.toastOnSourceErrorChange(
        'Proxmox', d.errors.proxmox, () => this.lastProxmoxError, (v) => (this.lastProxmoxError = v),
      );
    });
  }

  private toastOnSourceErrorChange(
    label: string,
    message: string | null,
    getLast: () => string | null,
    setLast: (value: string | null) => void,
  ): void {
    // "not configured" isn't a failure - running with only one of the two sources is a normal
    // setup and shouldn't greet every page load with an error toast.
    if (isRealSourceError(message) && message !== getLast()) {
      this.toast.show(`${label}: ${message}`);
    }
    setLast(message);
  }

  ngOnInit(): void {
    this.refresh(); // first paint over plain HTTP, before the websocket has connected/authenticated
    this.ws.connect();
    this.scheduleFallbackCheck();
  }

  ngOnDestroy(): void {
    this.destroyed = true;
    if (this.fallbackTimer) clearTimeout(this.fallbackTimer);
    this.ws.disconnect();
  }

  private async refresh(): Promise<void> {
    try {
      const data = await this.dashboardService.fetch();
      if (this.destroyed) return;
      this.data.set(data);
      this.hasLoadError = false;
    } catch {
      if (this.destroyed) return;
      // Edge-triggered like the NPM/Proxmox toasts above - the fallback timer retries this
      // every poll interval while the websocket is down, and a still-unreachable backend
      // shouldn't spam a new toast on every single retry.
      if (!this.hasLoadError) {
        this.toast.show(this.translate.instant('dashboard.apiUnreachable'));
      }
      this.hasLoadError = true;
    }
  }

  /** Safety net only - the websocket is the primary update path. Periodically checks whether it's
   * actually connected, and only falls back to an HTTP refresh while it isn't (e.g. a proxy that
   * doesn't forward websocket upgrades, or a dropped connection still reconnecting). */
  private scheduleFallbackCheck(): void {
    const interval = Math.max((this.data()?.poll_interval_seconds || 5) * 1000, 5000);
    this.fallbackTimer = setTimeout(async () => {
      if (this.destroyed) return;
      if (!this.ws.connected() && !this.editMode()) {
        await this.refresh();
      }
      this.scheduleFallbackCheck();
    }, interval);
  }

  /** "/" jumps to the tile filter (unless the user is already typing somewhere), Escape clears it. */
  @HostListener('document:keydown', ['$event'])
  onKeydown(event: KeyboardEvent): void {
    const target = event.target as HTMLElement | null;
    const typing = !!target && (/^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName) || target.isContentEditable);
    if (event.key === '/' && !typing && !event.ctrlKey && !event.metaKey && !event.altKey) {
      event.preventDefault();
      this.filterInput()?.nativeElement.focus();
    } else if (event.key === 'Escape' && target === this.filterInput()?.nativeElement) {
      this.filter.set('');
      this.filterInput()?.nativeElement.blur();
    }
  }

  /** Enter in the filter opens the tile if exactly one is left - type a few letters, hit Enter. */
  openSingleMatch(): void {
    const tiles = this.sections().flatMap((s) => s.tiles);
    if (this.isFiltering() && tiles.length === 1 && tiles[0].href) {
      window.open(tiles[0].href, '_blank', 'noopener');
    }
  }

  ringDash(percentValue: number): string {
    const filled = (Math.max(percentValue, 1) / 100) * RING_CIRCUMFERENCE;
    return `${filled.toFixed(1)} ${RING_CIRCUMFERENCE.toFixed(1)}`;
  }

  sectionDomId(section: DashboardSection): string {
    return section.id !== null ? `section-${section.id}` : `section-${section.name}`;
  }

  scrollToSection(section: DashboardSection): void {
    document.getElementById(this.sectionDomId(section))?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  get generatedAtLabel(): string {
    const d = this.data();
    if (!d?.generated_at) return this.translate.instant('dashboard.noDataYet');
    const time = new Date(d.generated_at).toLocaleTimeString(this.translate.currentLang() ?? undefined);
    return `${this.translate.instant('dashboard.updated')}: ${time}`;
  }

  tileColumnClass(): string {
    const size = this.data()?.dashboard.tile_size ?? 'medium';
    return TILE_COLUMN_CLASSES[size];
  }

  hasCategories(): boolean {
    return this.data()?.sections.some((s) => s.id !== null) ?? false;
  }

  /** The two built-in sections arrive from the backend as the fixed strings "Dienste"/
   * "Infrastruktur" (see app.dashboard_view - never localized server-side); a custom category's
   * name is arbitrary admin-authored text and is shown exactly as entered, untranslated. */
  sectionLabel(section: DashboardSection): string {
    if (section.id !== null || section.readonly) return section.name;
    const key = section.name === 'Infrastruktur' ? 'dashboard.infrastructure' : 'dashboard.services';
    return this.translate.instant(key);
  }

  async toggleEditMode(): Promise<void> {
    if (this.editMode()) {
      this.editMode.set(false);
      await this.refresh(); // reconcile with the authoritative server state we've been ignoring
    } else {
      this.filter.set(''); // editing always works on the full, unfiltered grid
      this.editMode.set(true);
    }
  }

  async onTileDrop(event: CdkDragDrop<Tile[]>): Promise<void> {
    const current = this.data();
    if (!current) return;

    // without any custom category, the two sections are the fixed Dienste/Infrastruktur split -
    // a service can't semantically become a guest tile or vice versa, so cross-section moves are
    // only meaningful once the admin has created at least one real category.
    if (event.previousContainer !== event.container && !this.hasCategories()) {
      return;
    }

    const targetSection = current.sections.find((s) => s.tiles === event.container.data);
    const sourceSection = current.sections.find((s) => s.tiles === event.previousContainer.data);
    if (!targetSection || !sourceSection) return;

    if (sourceSection === targetSection) {
      moveItemInArray(targetSection.tiles, event.previousIndex, event.currentIndex);
    } else {
      transferArrayItem(
        sourceSection.tiles,
        targetSection.tiles,
        event.previousIndex,
        event.currentIndex,
      );
    }
    this.data.set({ ...current, sections: [...current.sections] });

    const updates = targetSection.tiles.map((tile, index) => ({
      item_id: tile.item_id,
      sort_order: index,
      ...(sourceSection !== targetSection ? { category_id: targetSection.id } : {}),
    }));
    if (sourceSection !== targetSection) {
      updates.push(
        ...sourceSection.tiles.map((tile, index) => ({ item_id: tile.item_id, sort_order: index })),
      );
    }

    this.savingEdit.set(true);
    try {
      await this.adminService.updateDashboardItems(current.dashboard.id, updates);
    } catch {
      this.toast.show(this.translate.instant('dashboard.saveFailedReload'), 'warning');
    } finally {
      this.savingEdit.set(false);
    }
  }

  async addCategory(): Promise<void> {
    const name = this.newCategoryName.trim();
    const dashboardId = this.data()?.dashboard.id;
    if (!name || !dashboardId) return;
    this.newCategoryName = '';
    try {
      await this.adminService.createCategory(dashboardId, name);
      await this.refresh();
    } catch {
      this.toast.show(this.translate.instant('dashboard.createFailed'), 'warning');
    }
  }

  async renameCategory(section: DashboardSection, name: string): Promise<void> {
    const dashboardId = this.data()?.dashboard.id;
    if (section.id === null || !dashboardId || !name.trim()) return;
    try {
      await this.adminService.updateCategory(dashboardId, section.id, { name: name.trim() });
      section.name = name.trim();
    } catch {
      this.toast.show(this.translate.instant('dashboard.renameFailed'), 'warning');
    }
  }

  async deleteCategory(section: DashboardSection): Promise<void> {
    const dashboardId = this.data()?.dashboard.id;
    if (section.id === null || !dashboardId) return;
    if (!confirm(this.translate.instant('dashboard.deleteCategoryConfirm', { name: section.name }))) return;
    try {
      await this.adminService.deleteCategory(dashboardId, section.id);
      await this.refresh();
    } catch {
      this.toast.show(this.translate.instant('dashboard.deleteFailed'), 'warning');
    }
  }

  async moveCategory(section: DashboardSection, direction: -1 | 1): Promise<void> {
    const dashboardId = this.data()?.dashboard.id;
    if (section.id === null || !dashboardId) return;
    try {
      const categories = await this.adminService.listCategories(dashboardId);
      const index = categories.findIndex((c) => c.id === section.id);
      const neighborIndex = index + direction;
      if (index === -1 || neighborIndex < 0 || neighborIndex >= categories.length) return;

      const current = categories[index];
      const neighbor = categories[neighborIndex];
      await this.adminService.updateCategory(dashboardId, current.id, { sort_order: neighbor.sort_order });
      await this.adminService.updateCategory(dashboardId, neighbor.id, { sort_order: current.sort_order });
      await this.refresh();
    } catch {
      this.toast.show(this.translate.instant('dashboard.moveFailed'), 'warning');
    }
  }
}
