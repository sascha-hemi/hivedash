import { HttpErrorResponse } from '@angular/common/http';
import { Component, OnInit, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router } from '@angular/router';
import { TranslatePipe, TranslateService } from '@ngx-translate/core';

import { AuthService } from '../../core/auth.service';
import { ToastService } from '../../core/toast.service';
import { LanguageSwitcher } from '../../i18n/language-switcher';

@Component({
  selector: 'app-login',
  imports: [FormsModule, TranslatePipe, LanguageSwitcher],
  templateUrl: './login.html',
  styleUrl: './login.scss',
})
export class LoginPage implements OnInit {
  private readonly auth = inject(AuthService);
  private readonly router = inject(Router);
  private readonly route = inject(ActivatedRoute);
  private readonly translate = inject(TranslateService);
  private readonly toast = inject(ToastService);

  email = '';
  password = '';
  readonly submitting = signal(false);
  readonly oidcEnabled = signal(false);

  async ngOnInit(): Promise<void> {
    // set by the backend when an SSO round-trip ends badly (see /api/auth/oidc/callback)
    const error = this.route.snapshot.queryParamMap.get('error');
    if (error === 'sso') this.toast.show(this.translate.instant('login.ssoFailed'));
    if (error === 'inactive') this.toast.show(this.translate.instant('login.accountInactive'));

    this.oidcEnabled.set(await this.auth.oidcEnabled().catch(() => false));
  }

  async submit(): Promise<void> {
    this.submitting.set(true);
    try {
      await this.auth.login(this.email, this.password);
      await this.router.navigateByUrl('/');
    } catch (err) {
      // "wrong password" is only one way a login can fail - saying so when the server is down
      // or the account is temporarily throttled sends people off resetting a correct password
      const status = err instanceof HttpErrorResponse ? err.status : 0;
      const key =
        status === 401 ? 'login.invalidCredentials'
        : status === 429 ? 'login.tooManyAttempts'
        : 'login.serverUnreachable';
      this.toast.show(this.translate.instant(key));
    } finally {
      this.submitting.set(false);
    }
  }

  loginWithOidc(): void {
    window.location.href = '/api/auth/oidc/login';
  }
}
