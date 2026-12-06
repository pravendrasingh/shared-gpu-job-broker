import { CommonModule } from '@angular/common';
import { Component, EventEmitter, Input, Output } from '@angular/core';
import { Job } from '../models';

/**
 * The queue, in the exact order the scheduler will place it.
 * "wait" grows live for jobs that have not started yet.
 */
@Component({
  selector: 'queue-table',
  standalone: true,
  imports: [CommonModule],
  template: `
    <div class="empty" *ngIf="!jobs.length">queue is empty</div>
    <table *ngIf="jobs.length">
      <thead>
        <tr>
          <th>#</th><th>Job</th><th>Team</th><th class="num">GPUs</th>
          <th class="num">Est</th><th>Pri</th><th class="num">Wait</th><th></th>
        </tr>
      </thead>
      <tbody>
        <tr *ngFor="let j of jobs">
          <td class="muted">{{ j.position }}</td>
          <td class="job-id">{{ short(j.id) }}</td>
          <td class="team">{{ j.team }}</td>
          <td class="num">{{ j.gpus }}</td>
          <td class="num">{{ j.est_minutes }}m</td>
          <td><span class="badge" [class.high]="j.priority === 'high'"
                        [class.normal]="j.priority === 'normal'"
                        [class.low]="j.priority === 'low'">{{ j.priority }}</span></td>
          <td class="num" [style.color]="waitColor(j.wait_minutes)">{{ fmtWait(j.wait_minutes) }}</td>
          <td style="text-align:right">
            <button class="rowbtn" (click)="cancel.emit(j.id)">cancel</button>
          </td>
        </tr>
      </tbody>
    </table>
  `
})
export class QueueTable {
  @Input({ required: true }) jobs: Job[] = [];
  @Output() cancel = new EventEmitter<string>();

  short(id: string): string {
    return id.slice(0, 8);
  }

  fmtWait(w: number | null): string {
    if (w === null) return '-';
    if (w < 60) return `${Math.floor(w)}m`;
    return `${Math.floor(w / 60)}h ${Math.floor(w % 60)}m`;
  }

  waitColor(w: number | null): string {
    if (w === null) return '';
    if (w > 60) return 'var(--bad)';
    if (w > 20) return 'var(--warn)';
    return '';
  }
}
