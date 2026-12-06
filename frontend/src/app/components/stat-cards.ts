import { CommonModule } from '@angular/common';
import { Component, Input } from '@angular/core';
import { Overview } from '../models';

/** Six headline numbers: queue, running, nodes, cost, GPU-hours, idle cost. */
@Component({
  selector: 'stat-cards',
  standalone: true,
  imports: [CommonModule],
  template: `
    <div class="stats" *ngIf="overview as o">
      <div class="stat"><div class="label">Queued</div><div class="value">{{ o.counts.queued }}</div></div>
      <div class="stat"><div class="label">Running</div><div class="value good">{{ o.counts.running }}</div></div>
      <div class="stat">
        <div class="label">Nodes alive</div>
        <div class="value">{{ o.nodes.alive }}<span class="muted" style="font-size:13px"> / {{ o.nodes.max }}</span></div>
      </div>
      <div class="stat"><div class="label">Cost so far</div><div class="value accent">&#36;{{ money(o.cost.total) }}</div></div>
      <div class="stat"><div class="label">GPU-hours</div><div class="value">{{ o.cost.gpu_hours.toFixed(1) }}</div></div>
      <div class="stat"><div class="label">Idle cost</div><div class="value">{{ money(o.cost.idle) }}</div></div>
    </div>
  `
})
export class StatCards {
  @Input({ required: true }) overview: Overview | null = null;

  money(n: number): string {
    return n.toFixed(2);
  }
}
