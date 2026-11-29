import { NgTemplateOutlet } from '@angular/common';
import { Component, Input } from '@angular/core';

import { TranslatePipe } from '@ngx-translate/core';

import { initials } from '../../core/format';
import { CustomTile } from '../../core/models';

@Component({
  selector: 'app-custom-card',
  imports: [NgTemplateOutlet, TranslatePipe],
  templateUrl: './custom-card.html',
})
export class CustomCard {
  @Input({ required: true }) tile!: CustomTile;

  /** Where the link goes, without the scheme - enough to tell two similarly named entries apart. */
  get hostLabel(): string {
    return (this.tile.href ?? '').replace(/^[a-z][a-z0-9+.-]*:\/\//i, '').replace(/\/$/, '');
  }

  get initials(): string {
    return initials(this.tile.name);
  }
}
