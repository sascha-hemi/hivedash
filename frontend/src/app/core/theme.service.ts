import { Injectable, signal } from '@angular/core';

export type Theme = 'light' | 'dark';

const STORAGE_KEY = 'hivedash.theme';

/** Light/dark switch. Tabler follows the `data-bs-theme` attribute on <html>; the choice is kept
 * per browser in localStorage (it's a property of the screen someone is sitting at, not of the
 * account). index.html applies the stored value before Angular starts so the page never flashes
 * in the wrong theme - keep its inline script in sync with STORAGE_KEY. */
@Injectable({ providedIn: 'root' })
export class ThemeService {
  readonly theme = signal<Theme>(this.read());

  constructor() {
    this.apply(this.theme());
  }

  toggle(): void {
    const next: Theme = this.theme() === 'dark' ? 'light' : 'dark';
    this.theme.set(next);
    this.apply(next);
    try {
      localStorage.setItem(STORAGE_KEY, next);
    } catch {
      // private mode / storage disabled - the switch still works for this page load
    }
  }

  private read(): Theme {
    try {
      const stored = localStorage.getItem(STORAGE_KEY);
      if (stored === 'light' || stored === 'dark') return stored;
    } catch {
      // fall through to the default
    }
    return 'dark';
  }

  private apply(theme: Theme): void {
    document.documentElement.setAttribute('data-bs-theme', theme);
  }
}
