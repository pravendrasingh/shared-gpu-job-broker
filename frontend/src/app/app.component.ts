import { CommonModule } from '@angular/common';
import { Component, OnDestroy, OnInit } from '@angular/core';
import { forkJoin } from 'rxjs';
import { BrokerApi } from './api';
import { CostReport, Job, NodeInfo, Overview } from './models';
import { CostTable } from './components/cost-table';
import { NodesTable } from './components/nodes-table';
import { QueueTable } from './components/queue-table';
import { StatCards } from './components/stat-cards';
import { SubmitForm } from './components/submit-form';

/**
 * Root component: polls the broker API every 2 seconds and hands the
 * snapshots to the four display components. All state lives in the
 * backend; this page is a pure projection of it.
 */
@Component({
  selector: 'app-root',
  standalone: true,
  imports: [CommonModule, StatCards, QueueTable, NodesTable, CostTable, SubmitForm],
  template: `
    <div class="app">
      <header class="topbar">
        <div>
          <h1>Northwind GPU Job Broker</h1>
          <div class="sub">shared cluster &middot; simulated clock &middot; policy {{ overview?.policy ?? '...' }}</div>
        </div>
        <div class="clock" *ngIf="overview">
          <div class="clock-time">{{ overview.clock }}</div>
          <div class="clock-sub">virtual time &middot; running at {{ overview.speed }}x real time</div>
        </div>
      </header>

      <div class="banner" *ngIf="loading && !overview">loading cluster state&hellip;</div>
      <div class="banner error" *ngIf="error">
        {{ error }}
        <button (click)="refresh()">retry</button>
      </div>

      <stat-cards [overview]="overview"></stat-cards>

      <div class="grid">
        <section class="card">
          <h2>Queue <span class="count" *ngIf="queue">{{ queue.length }}</span></h2>
          <submit-form (changed)="refresh()"></submit-form>
          <queue-table [jobs]="queue" (cancel)="onCancel($event)"></queue-table>
        </section>

        <section class="card">
          <h2>Nodes <span class="count" *ngIf="nodes">{{ nodes.length }} / 10</span></h2>
          <nodes-table [nodes]="nodes"></nodes-table>
        </section>
      </div>

      <section class="card">
        <h2>Cost by team <span class="count">last 48h</span></h2>
        <cost-table [report]="cost"></cost-table>
      </section>

      <footer>
        Jobs run on a simulated clock (nothing real executes). Team isolation: a node hosts one
        team's jobs at a time. Idle nodes are reaped after 5 min. Costs: you pay for the GPUs you
        use; idle time follows the node's last user.
      </footer>
    </div>
  `
})
export class AppComponent implements OnInit, OnDestroy {
  overview: Overview | null = null;
  queue: Job[] = [];
  nodes: NodeInfo[] = [];
  cost: CostReport | null = null;
  loading = true;
  error: string | null = null;

  private timer: ReturnType<typeof setInterval> | null = null;

  constructor(private api: BrokerApi) {}

  ngOnInit(): void {
    this.refresh();
    this.timer = setInterval(() => this.refresh(), 2000);
  }

  ngOnDestroy(): void {
    if (this.timer) clearInterval(this.timer);
  }

  refresh(): void {
    // one round trip per resource, all in parallel; a failed poll is non-fatal
    forkJoin({
      overview: this.api.overview(),
      queue: this.api.queue(),
      nodes: this.api.nodes(),
      cost: this.api.cost()
    }).subscribe({
      next: (res) => {
        this.overview = res.overview;
        this.queue = res.queue;
        this.nodes = res.nodes;
        this.cost = res.cost;
        this.error = null;
        this.loading = false;
      },
      error: () => {
        this.error = 'API unreachable - is the backend running on port 8000?';
      }
    });
  }

  onCancel(jobId: string): void {
    this.api.cancel(jobId).subscribe({ next: () => this.refresh(), error: () => this.refresh() });
  }
}
