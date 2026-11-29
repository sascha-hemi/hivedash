import { NgTemplateOutlet } from '@angular/common';
import { Component, Input } from '@angular/core';
import { TranslatePipe } from '@ngx-translate/core';

import { formatMemPair, initials, kindLabel, percent } from '../../core/format';
import { InfrastructureTile } from '../../core/models';
import { ContainerList } from './container-list';

@Component({
  selector: 'app-infra-card',
  imports: [NgTemplateOutlet, TranslatePipe, ContainerList],
  templateUrl: './infra-card.html',
})
export class InfraCard {
  @Input({ required: true }) tile!: InfrastructureTile;

  get running(): boolean {
    return this.tile.status === 'running';
  }

  /** i18n key for the two everyday states; anything else Proxmox reports ("paused", ...) is
   * shown as-is rather than mislabelled. */
  get statusKey(): string | null {
    if (this.tile.status === 'running') return 'tile.running';
    if (this.tile.status === 'stopped') return 'tile.stopped';
    return null;
  }

  get firstIp(): string | null {
    return this.tile.ip_addresses?.length ? this.tile.ip_addresses[0] : null;
  }

  get cpuPercent(): number | null {
    return this.tile.cpu != null ? percent(this.tile.cpu) : null;
  }

  get memPercent(): number {
    return percent(this.tile.mem, this.tile.maxmem);
  }

  get memLabel(): string | null {
    if (this.tile.mem == null || !this.tile.maxmem) return null;
    return formatMemPair(this.tile.mem, this.tile.maxmem);
  }

  get initials(): string {
    return initials(this.tile.name);
  }

  get kindLabel(): string {
    return kindLabel(this.tile.kind);
  }
}
