import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  createPayment,
  getPayment,
  listPayments,
  reconcile,
  type Payment,
  type PaymentDetail,
  type PaymentInput,
} from "./api";
import { formatMoney, toCents } from "./money";

const SCENARIOS = [
  ["approve", "Provider approves"],
  ["decline", "Provider declines"],
  ["flaky", "Fails once, then recovers"],
  ["outage", "Provider is down"],
  ["lost_response", "Charges, but the response is lost"],
];

const MEANING: Record<Payment["status"], string> = {
  approved: "The provider confirmed the charge.",
  declined: "The provider rejected the charge. No money moved.",
  failed: "No charge exists at the provider. It is safe to try again.",
  unknown:
    "The provider never answered, so the customer may have been charged. Run reconciliation before trying again.",
  pending: "The charge is still in progress.",
};

export function App() {
  const [payments, setPayments] = useState<Payment[]>([]);
  const [selected, setSelected] = useState<PaymentDetail | null>(null);
  const [last, setLast] = useState<{ input: PaymentInput; key: string } | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => setPayments(await listPayments()), []);

  const run = useCallback(async (action: () => Promise<void>) => {
    setBusy(true);
    setMessage("");
    try {
      await action();
    } catch (error) {
      setMessage(
        error instanceof TypeError
          ? "Can't reach the API. Check that it is running on port 8000."
          : (error as Error).message,
      );
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void run(refresh);
  }, [run, refresh]);

  const send = (input: PaymentInput, key: string) =>
    run(async () => {
      // Remember the key first: if this request fails, retrying must reuse it.
      setLast({ input, key });
      const { payment, replayed } = await createPayment(input, key);
      setSelected(payment);
      setMessage(
        replayed
          ? "Same request, same payment: the API returned the original and did not charge again."
          : `Payment ${payment.status}.`,
      );
      await refresh();
    });

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const cents = toCents(String(form.get("amount")));
    if (cents === null) {
      setMessage("Enter an amount greater than 0 with up to two decimals, like 129.90.");
      return;
    }
    void send(
      {
        amount_cents: cents,
        currency: String(form.get("currency")),
        description: String(form.get("description")),
        scenario: String(form.get("scenario")),
      },
      crypto.randomUUID(),
    );
  };

  const settle = () =>
    run(async () => {
      const { checked, settled, mismatched } = await reconcile();
      setMessage(
        checked === 0
          ? "Nothing to reconcile."
          : `Checked ${checked}, settled ${settled}, amounts that don't match: ${mismatched}.`,
      );
      await refresh();
      if (selected) setSelected(await getPayment(selected.id));
    });

  return (
    <main>
      <header>
        <h1>Payment Gateway Lab</h1>
        <p>Break the payment provider on purpose and check that nobody is charged twice.</p>
      </header>

      <div className="columns">
        <form onSubmit={submit}>
          <h2>New payment</h2>
          <div className="row">
            <label>
              Amount
              <input name="amount" defaultValue="129.90" inputMode="decimal" required />
            </label>
            <label>
              Currency
              <select name="currency">
                <option>PEN</option>
                <option>USD</option>
              </select>
            </label>
          </div>
          <label>
            Description
            <input name="description" defaultValue="Order 1042" maxLength={140} required />
          </label>
          <label>
            Provider behavior
            <select name="scenario">
              {SCENARIOS.map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <button disabled={busy}>Pay</button>
          <button
            type="button"
            className="secondary"
            disabled={busy || !last}
            onClick={() => last && send(last.input, last.key)}
          >
            Send the last request again
          </button>
          <p className="message" role="status">
            {message}
          </p>
        </form>

        <section aria-label="Payment detail">
          <h2>Detail</h2>
          {selected ? (
            <>
              <p className="amount">
                {formatMoney(selected.amount_cents, selected.currency)}{" "}
                <Badge status={selected.status} />
              </p>
              <p>{MEANING[selected.status]}</p>
              <ol>
                {selected.events.map((event, index) => (
                  <li key={index}>
                    <time>{new Date(event.created_at).toLocaleTimeString()}</time>
                    {event.detail}
                  </li>
                ))}
              </ol>
              <h3>Ledger entries</h3>
              {selected.entries.length === 0 ? (
                <p className="muted">None. Only confirmed money is recorded.</p>
              ) : (
                <ul className="entries">
                  {selected.entries.map((entry) => (
                    <li key={entry.account}>
                      <code>{entry.account}</code>
                      <span className="number">
                        {formatMoney(entry.amount_cents, entry.currency)}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </>
          ) : (
            <p className="muted">Create a payment or pick one from the list.</p>
          )}
        </section>
      </div>

      <section aria-label="Payments">
        <div className="bar">
          <h2>Payments</h2>
          <button className="secondary" disabled={busy} onClick={settle}>
            Run reconciliation
          </button>
        </div>
        {payments.length === 0 ? (
          <p className="muted">No payments yet.</p>
        ) : (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Description</th>
                  <th className="number">Amount</th>
                  <th>Status</th>
                  <th>Provider reference</th>
                </tr>
              </thead>
              <tbody>
                {payments.map((payment) => (
                  <tr key={payment.id}>
                    <td>
                      <button
                        className="link"
                        onClick={() =>
                          run(async () => setSelected(await getPayment(payment.id)))
                        }
                      >
                        {payment.description}
                      </button>
                    </td>
                    <td className="number">
                      {formatMoney(payment.amount_cents, payment.currency)}
                    </td>
                    <td>
                      <Badge status={payment.status} />
                    </td>
                    <td>
                      <code>{payment.provider_ref ?? "none"}</code>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </main>
  );
}

function Badge({ status }: { status: Payment["status"] }) {
  return <span className={`badge ${status}`}>{status}</span>;
}
