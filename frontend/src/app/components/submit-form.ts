import { CommonModule } from '@angular/common';
import { Component, EventEmitter, Output } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { BrokerApi } from '../api';
import { NewJob, Priority } from '../models';

/**
 * Submit a job through the real API. The client_key is generated here;
 * submitting twice with the same key would not create a second job
 * (idempotency is enforced by the broker).
 */
@Component({
  selector: 'submit-form',
  standalone: true,
  imports: [CommonModule, FormsModule],
  template: `
    <form class="form" (ngSubmit)="submit()">
      <label>Team
        <input name="team" [(ngModel)]="team" list="teams" required />
        <datalist id="teams">
          <option value="vision"></option><option value="speech"></option>
          <option value="nlp"></option><option value="forecast"></option>
          <option value="platform"></option>
        </datalist>
      </label>
      <label>GPUs
        <select name="gpus" [(ngModel)]="gpus">
          <option [ngValue]="1">1</option><option [ngValue]="2">2</option>
          <option [ngValue]="4">4</option><option [ngValue]="8">8</option>
        </select>
      </label>
      <label>Est. minutes
        <input type="number" min="1" name="est" [(ngModel)]="est" required />
      </label>
      <label>Priority
        <select name="priority" [(ngModel)]="priority">
          <option value="low">low</option><option value="normal">normal</option>
          <option value="high">high</option>
        </select>
      </label>
      <button type="submit" [disabled]="busy">submit job</button>
      <div class="hint">The simulated job runs for its estimated duration; cancel it anytime.</div>
      <div class="flash" [class.ok]="flashOk" [class.bad]="!flashOk" *ngIf="flash">{{ flash }}</div>
    </form>
  `
})
export class SubmitForm {
  @Output() changed = new EventEmitter<void>();

  team = 'vision';
  gpus = 1;
  est = 30;
  priority: Priority = 'normal';
  busy = false;
  flash = '';
  flashOk = true;

  constructor(private api: BrokerApi) {}

  submit(): void {
    if (!this.team.trim() || this.est <= 0) return;
    this.busy = true;
    const body: NewJob = {
      team: this.team.trim(),
      gpus: this.gpus,
      estimated_minutes: this.est,
      priority: this.priority,
      // a fresh key per click; a real client would reuse a key to retry idempotently
      client_key: `web-${Date.now()}-${Math.floor(Math.random() * 1e6)}`
    };
    this.api.submit(body).subscribe({
      next: (job) => {
        this.flashOk = true;
        this.flash = `accepted ${job.id.slice(0, 8)} - state ${job.state}`;
        this.changed.emit();
      },
      error: (err) => {
        this.flashOk = false;
        this.flash = `rejected: ${JSON.stringify(err.error ?? err)}`;
      },
      complete: () => (this.busy = false)
    });
  }
}
