import { CommonModule } from '@angular/common';
import { Component, Input } from '@angular/core';
import { NodeInfo } from '../models';

/** One row per live node: type, state, owning team, GPU occupancy, cost so far. */
@Component({
  selector: 'nodes-table',
  standalone: true,
  imports: [CommonModule],
  template: `
    <div class="empty" *ngIf="!nodes.length">no nodes alive - the reaper works well</div>
    <table *ngIf="nodes.length">
      <thead>
        <tr>
          <th>Node</th><th>Type</th><th>State</th><th>Team</th>
          <th>GPUs</th><th class="num">Idle</th><th class="num">Cost</th>
        </tr>
      </thead>
      <tbody>
        <tr *ngFor="let n of nodes">
          <td class="job-id">{{ n.id }}</td>
          <td>{{ n.type }}</td>
          <td>
            <span class="badge" [class.wait]="n.state === 'launching'"
                  [class.ok]="n.state === 'ready'">{{ n.state }}</span>
          </td>
          <td class="team" *ngIf="n.team">{{ n.team }}<span class="muted" *ngIf="n.idle_minutes !== null"> (idle)</span></td>
          <td *ngIf="!n.team" class="muted">{{ n.idle_minutes !== null ? 'free' : '-' }}</td>
          <td>
            <div class="bar-cell">
              <div class="bar"><span [style.width.%]="pct(n)"></span></div>
              <small>{{ n.used_gpus }}/{{ n.gpus }}</small>
            </div>
          </td>
          <td class="num muted">{{ fmtIdle(n) }}</td>
          <td class="num">&#36;{{ n.cost_so_far.toFixed(2) }}</td>
        </tr>
      </tbody>
    </table>
  `
})
export class NodesTable {
  @Input({ required: true }) nodes: NodeInfo[] = [];

  pct(n: NodeInfo): number {
    return n.gpus === 0 ? 0 : (n.used_gpus / n.gpus) * 100;
  }

  fmtIdle(n: NodeInfo): string {
    return n.idle_minutes === null ? '-' : `${Math.floor(n.idle_minutes)}m`;
  }
}
