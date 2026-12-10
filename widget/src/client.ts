// The two ways to reach my-voice: the session WebSocket and REST, both with the short-lived
// widget token, refreshed through the host's getToken().

export type TokenSource = () => Promise<string | { token: string; session_id?: string }>;

export interface Credentials {
  endpoint: string;
  sessionId: string;
  token: string;
}

export interface Handlers {
  message(m: any): void;
  error(message: string): void;
  closed(): void;
}

const RETRIES = 5;

export class Client {
  private ws: WebSocket | null = null;
  private done = false;
  private failures = 0;
  private refreshed = false;
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor(private auth: Credentials, private getToken: TokenSource | undefined, private on: Handlers) {}

  connect() {
    const base = this.auth.endpoint.replace(/\/+$/, "").replace(/^http/, "ws");
    const ws = new WebSocket(`${base}/v1/sessions/${encodeURIComponent(this.auth.sessionId)}/stream`);
    this.ws = ws;
    ws.onopen = () => ws.send(JSON.stringify({ type: "auth", token: this.auth.token }));
    ws.onmessage = (e) => {
      const m = JSON.parse(e.data);
      if (m.type === "ready") {
        this.failures = 0;
        this.refreshed = false;
      }
      this.on.message(m);
    };
    ws.onclose = (e) => {
      if (this.done) return;
      this.on.closed();
      void this.reconnect(e.code);
    };
  }

  private async reconnect(code: number) {
    if (code === 4403) return this.on.error("this page's origin is not allowed by the voice server");
    if (code === 4401) {
      if (this.refreshed || !(await this.refresh())) return this.on.error("voice session expired");
      this.refreshed = true;
      return this.connect();
    }
    if (++this.failures > RETRIES) return this.on.error("lost the connection to the voice server");
    this.timer = setTimeout(() => this.connect(), 1000 * 2 ** (this.failures - 1));
  }

  private async refresh(): Promise<boolean> {
    if (!this.getToken) return false;
    try {
      const got = await this.getToken();
      const next = typeof got === "string" ? { token: got, session_id: undefined } : got;
      if (this.done || !next?.token) return false;
      this.auth.token = next.token;
      if (next.session_id) this.auth.sessionId = next.session_id;
      return true;
    } catch {
      return false;
    }
  }

  /** False when there is no open connection to send on. */
  send(message: object | ArrayBuffer): boolean {
    if (this.ws?.readyState !== 1) return false;
    this.ws.send(message instanceof ArrayBuffer ? message : JSON.stringify(message));
    return true;
  }

  async rest(method: "GET" | "POST", path: string): Promise<any> {
    const call = () =>
      fetch(`${this.auth.endpoint.replace(/\/+$/, "")}${path.replace("{id}", encodeURIComponent(this.auth.sessionId))}`,
        { method, headers: { Authorization: `Bearer ${this.auth.token}` } });
    let res = await call();
    if (res.status === 401 && (await this.refresh())) res = await call();
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.detail ?? `voice server answered ${res.status}`);
    return body;
  }

  close() {
    this.done = true;
    clearTimeout(this.timer);
    this.ws?.close();
  }
}
