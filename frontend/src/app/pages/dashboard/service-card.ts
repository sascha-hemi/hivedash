import { NgTemplateOutlet } from '@angular/common';
import { Component, Input } from '@angular/core';
import { TranslatePipe } from '@ngx-translate/core';

import { formatMemPair, initials, kindLabel, percent, statusDotTitleKey } from '../../core/format';
import { ServiceTile } from '../../core/models';
import { ContainerList } from './container-list';

@Component({
  selector: 'app-service-card',
  imports: [NgTemplateOutlet, TranslatePipe, ContainerList],
  templateUrl: './service-card.html',
})
export class ServiceCard {
  @Input({ required: true }) tile!: ServiceTile;

  get dotTitleKey(): string {
    return statusDotTitleKey(this.tile.online);
  }

  get subLine(): string {
    if (this.tile.vm) {
      return `${this.tile.vm.node} · ${kindLabel(this.tile.vm.kind)} ${this.tile.vm.vmid}`;
    }
    if (this.tile.forward_host) {
      return `→ ${this.tile.forward_host}:${this.tile.forward_port}`;
    }
    return '';
  }

  /** The domain, shown under the name - unless the name already IS the domain (an unmatched
   * proxy host with no custom name), where repeating it would just be noise. */
  get domainLine(): string {
    const domain = this.tile.domain_names?.[0] ?? '';
    return domain && domain !== this.tile.name ? domain : '';
  }

  /** Stats are only meaningful while the matched guest is actually running. */
  private get liveVm() {
    return this.tile.vm?.status === 'running' ? this.tile.vm : null;
  }

  get cpuPercent(): number | null {
    return this.liveVm?.cpu != null ? percent(this.liveVm.cpu) : null;
  }

  get memPercent(): number {
    return percent(this.liveVm?.mem, this.liveVm?.maxmem);
  }

  get memLabel(): string | null {
    if (this.liveVm?.mem == null || !this.liveVm.maxmem) return null;
    return formatMemPair(this.liveVm.mem, this.liveVm.maxmem);
  }

  get initials(): string {
    return initials(this.tile.name);
  }
}
