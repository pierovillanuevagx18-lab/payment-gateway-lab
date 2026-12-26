const BASE = import.meta.env.VITE_API_URL ?? "http://localhost:8000";

export type Status = "pending" | "approved" | "declined" | "unknown" | "failed";

export interface Payment {
  id: string;
  amount_cents: number;
  currency: string;
  description: string;
  status: Status;
  provider_ref: string | null;
  created_at: string;
}

export interface PaymentDetail extends Payment {
  events: { kind: string; detail: string; created_at: string }[];
  entries: { account: string; amount_cents: number; currency: string }[];
}

export interface PaymentInput {
  amount_cents: number;
  currency: string;
  description: string;
  scenario: string;
}

async function request<T>(path: string, init?: RequestInit): Promise<[T, Response]> {
  const response = await fetch(BASE + path, init);
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    throw new Error(typeof detail === "string" ? detail : `HTTP ${response.status}`);
  }
  return [body as T, response];
}

export const listPayments = async () => (await request<Payment[]>("/payments"))[0];

export const getPayment = async (id: string) =>
  (await request<PaymentDetail>(`/payments/${id}`))[0];

export const reconcile = async () =>
  (
    await request<{ checked: number; settled: number; mismatched: number }>(
      "/reconciliation",
      { method: "POST" },
    )
  )[0];

export async function createPayment(input: PaymentInput, key: string) {
  const [payment, response] = await request<PaymentDetail>("/payments", {
    method: "POST",
    headers: { "Content-Type": "application/json", "Idempotency-Key": key },
    body: JSON.stringify(input),
  });
  return { payment, replayed: response.headers.get("Idempotent-Replayed") === "true" };
}
