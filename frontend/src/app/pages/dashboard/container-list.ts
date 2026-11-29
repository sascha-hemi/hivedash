import { Component, Input } from '@angular/core';
import { TranslatePipe } from '@ngx-translate/core';

import { ContainerInfo } from '../../core/models';

const MAX_SHOWN = 6;

/** The Docker containers on a tile: a "running / total" line and one chip per container
 * (running ones first - the backend already sorts them that way). Shared by every tile type
 * that can carry containers, so they all present them identically. */
@Component({
  selector: 'app-container-list',
  imports: [TranslatePipe],
  template: `
    <div class="hd-containers">
      <div class="hd-containers-head">
        <i class="ti ti-brand-docker"></i>
        {{ 'tile.containers' | translate: { running: running, total: containers.length } }}
      </div>
      <div class="hd-container-chips">
        @for (c of shown; track c.name) {
          <span class="hd-container" [class.is-idle]="c.state !== 'running'" [title]="c.image + ' · ' + (c.status || c.state)">
            <span class="hd-dot" [class.is-idle]="c.state !== 'running'"></span>{{ c.name }}
          </span>
        }
        @if (hidden.length) {
          <span class="hd-container" [title]="hiddenTitle">+{{ hidden.length }}</span>
        }
      </div>
    </div>
  `,
})
export class ContainerList {
  @Input({ required: true }) containers!: ContainerInfo[];

  get running(): number {
    return this.containers.filter((c) => c.state === 'running').length;
  }

  get shown(): ContainerInfo[] {
    return this.containers.slice(0, MAX_SHOWN);
  }

  get hidden(): ContainerInfo[] {
    return this.containers.slice(MAX_SHOWN);
  }

  get hiddenTitle(): string {
    return this.hidden.map((c) => c.name).join(', ');
  }
}
