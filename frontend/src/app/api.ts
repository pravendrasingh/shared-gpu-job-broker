import { HttpClient } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';
import { CostReport, Job, NewJob, NodeInfo, Overview } from './models';

/**
 * Thin client for the Job Broker REST API.
 * In dev, `ng serve` proxies /api to the backend on :8000 (proxy.conf.json).
 * In prod, the backend serves the built dashboard from the same origin.
 */
@Injectable({ providedIn: 'root' })
export class BrokerApi {
  private http = inject(HttpClient);

  overview(): Observable<Overview> {
    return this.http.get<Overview>('/api/overview');
  }

  queue(): Observable<Job[]> {
    return this.http.get<Job[]>('/api/queue');
  }

  nodes(): Observable<NodeInfo[]> {
    return this.http.get<NodeInfo[]>('/api/nodes');
  }

  /** cost for the last 48 virtual hours (the dashboard window) */
  cost(): Observable<CostReport> {
    return this.http.get<CostReport>('/api/cost', { params: { window: '48h' } });
  }

  submit(job: NewJob): Observable<Job> {
    return this.http.post<Job>('/api/jobs', job);
  }

  cancel(jobId: string): Observable<Job> {
    return this.http.post<Job>(`/api/jobs/${jobId}/cancel`, {});
  }
}
