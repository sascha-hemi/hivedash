import { NgTemplateOutlet } from '@angular/common';
import { Component, Input } from '@angular/core';

import { initials } from '../../core/format';
import { DockerHostTile } from '../../core/models';
import { ContainerList } from './container-list';

/** A Docker host that is not a known Proxmox guest (bare metal, another hypervisor) - its
 * containers have no guest tile to appear on, so the host gets a tile of its own. Links to the
 * manager (Portainer/Arcane) that reported it. */
@Component({
  selector: 'app-docker-card',
  imports: [NgTemplateOutlet, ContainerList],
  template: `
    @if (tile.href) {
      <a [href]="tile.href" target="_blank" rel="noopener" class="hd-tile">
        <ng-container *ngTemplateOutlet="body"></ng-container>
      </a>
    } @else {
      <div class="hd-tile"><ng-container *ngTemplateOutlet="body"></ng-container></div>
    }

    <ng-template #body>
      <div class="hd-tile-head">
        <span class="hd-avatar">{{ initials }}</span>
        <div class="hd-tile-title">
          <div class="hd-tile-name">{{ tile.name }}</div>
          @if (tile.host) {
            <div class="hd-tile-sub">{{ tile.host }}</div>
          }
        </div>
      </div>
      <app-container-list [containers]="tile.containers"></app-container-list>
      <div class="hd-tile-meta">{{ sourceLabel }}</div>
    </ng-template>
  `,
})
export class DockerCard {
  @Input({ required: true }) tile!: DockerHostTile;

  get initials(): string {
    return initials(this.tile.name);
  }

  get sourceLabel(): string {
    return this.tile.source === 'arcane' ? 'Arcane' : 'Portainer';
  }
}
