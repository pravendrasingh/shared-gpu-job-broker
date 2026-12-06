import { CommonModule } from '@angular/common';
import { Component, Input } from '@angular/core';
import { CostReport } from '../models';

/**
 * Per-team cost table for the current window, with a bar showing each
 * team's share of the total. The "platform" row holds costs no team
 * caused: fragmentation, failed launches, minimum-charge shortfalls.
 */
@Component({
  selector: 'cost-table',
  standalone: true,
  imports: [CommonModule],
  template: `
    <div class="empty" *ngIf="!report || !report.teams.length">no cost data in this window yet</div>
    <table *ngIf="report && report.teams.length">
      <thead>
        <tr>
          <th>Team</th><th class="num">GPU-hours</th><th class="num">Job cost</th>
          <th class="num">Idle cost</th><th class="num">Total</th><th style="width:30%">Share</th>
        </tr>
      </thead>
      <tbody>
        <tr *ngFor="let t of report.teams">
          <td class="team">{{ t.team }}</td>
          <td class="num">{{ t.gpu_hours.toFixed(1) }}</td>
          <td class="num">&#36;{{ money(t.job_cost) }}</td>
          <td class="num">&#36;{{ money(t.idle_cost) }}</td>
          <td class="num">&#36;{{ money(t.total) }}</td>
          <td>
            <div class="bar-cell">
              <div class="bar cost"><span [style.width.%]="share(t)"></span></div>
              <small>{{ share(t).toFixed(1) }}%</small>
            </div>
          </td>
        </tr>
        <tr class="total-row">
          <td>platform (idle waste, failed launches, min-charge)</td>
          <td class="num muted">-</td>
          <td class="num muted">-</td>
          <td class="num muted">-</td>
          <td class="num">&#36;{{ money(platformTotal) }}</td>
          <td></td>
        </tr>
        <tr class="total-row">
          <td>cluster total</td>
          <td class="num muted">-</td><td class="num muted">-</td><td class="num muted">-</td>
          <td class="num accent" style="color:var(--accent)">&#36;{{ money(report.total_cost) }}</td>
          <td></td>
        </tr>
      </tbody>
    </table>
  `
})
export class CostTable {
  @Input({ required: true }) report: CostReport | null = null;

  get platformTotal(): number {
    if (!this.report) return 0;
    return Object.values(this.report.platform).reduce((a, b) => a + b, 0);
  }

  money(n: number): string {
    return n.toFixed(2);
  }

  share(t: { total: number }): number {
    const total = this.report ? this.report.total_cost : 0;
    return total === 0 ? 0 : (t.total / total) * 100;
  }
}
