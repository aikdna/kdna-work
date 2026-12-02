import { useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { packGet, type PackDetail as PackDetailT } from "../api";
import { PageShell, PageBack, PageTitle } from "./PageShell";
import { AsyncNote } from "./AsyncState";

// Read-only pack detail: 私规点 (axioms/boundaries/value order), 范文/反例, and
// the measured baseline (temp-0 deterministic; product temp-0.2 has variance).
// No write operations here. Token scale (#3): text-body/text-caption + t-steps.
export function PackDetail({ name, onBack, embedded = false }: { name: string; onBack: () => void; embedded?: boolean }) {
  const { t } = useTranslation();
  const [detail, setDetail] = useState<PackDetailT | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  const [openAxiom, setOpenAxiom] = useState<number | null>(null);
  const [showPatterns, setShowPatterns] = useState(false);

  useEffect(() => {
    let current = true;
    setDetail(null); setFailed(false); setOpenAxiom(null); setShowPatterns(false);
    packGet(name).then(value => {
      if (!current) return;
      if (!value.ok) setFailed(true); else setDetail(value);
    }).catch(() => { if (current) setFailed(true); });
    return () => { current = false; };
  }, [name, retry]);

  const frame = (children: ReactNode) => embedded
    ? <div data-testid="pack-detail"><BackButton onBack={onBack} label={t("packs.back")} /><PageTitle>{detail?.name || name}</PageTitle><div className="mt-5">{children}</div></div>
    : <PageShell width="max-w-3xl" testId="pack-detail" ><BackButton onBack={onBack} label={t("packs.back")} /><PageTitle>{detail?.name || name}</PageTitle>{children}</PageShell>;

  if (!detail) return frame(<AsyncNote kind={failed ? "error" : "loading"} onRetry={failed ? () => setRetry(n => n + 1) : undefined} testId="pack-detail-state" />);

  const suiteLabel = detail.measurement
    ? t("packs.suiteSha", {
        sha: detail.measurement.suite_sha256.slice(0, 12),
        at: detail.measurement.measured_at,
      })
    : "";

  return frame(
    <>
      <div className="rounded-tokmd border border-line bg-panel px-t4 py-t3">
        <h2 className="text-title font-semibold tracking-tight">
          {detail.vertical} · {detail.name}
        </h2>
        <p className="text-caption text-faint font-mono mt-t1">
          {detail.asset_id} · {t("packs.version")} {detail.version}
        </p>
        <p className="text-body text-muted mt-t2">{detail.description}</p>
        {detail.asset.highest_question && (
          <p className="text-caption text-muted mt-t2">
            <span className="text-faint">{t("packs.highestQuestion")}: </span>
            {detail.asset.highest_question}
          </p>
        )}
      </div>

      <section className="mt-t6" data-testid="pack-detail-axioms">
        <h3 className="text-body font-semibold mb-t2">{t("packs.axioms")}</h3>
        <div className="space-y-t2">
          {detail.asset.axioms.map((ax, i) => (
            <button
              key={i}
              data-testid={`axiom-${i}`}
              onClick={() => setOpenAxiom(openAxiom === i ? null : i)}
              className="w-full text-left rounded-tokmd border border-line bg-paper px-t3 py-t2"
            >
              <span className="text-body">
                {i + 1}. {ax.one_sentence}
              </span>
              {openAxiom === i && ax.full_statement && (
                <span className="block text-caption text-muted mt-t1">{ax.full_statement}</span>
              )}
            </button>
          ))}
        </div>
      </section>

      {detail.asset.boundaries?.length ? (
        <section className="mt-t6" data-testid="pack-detail-boundaries">
          <h3 className="text-body font-semibold mb-t2">{t("packs.boundaries")}</h3>
          <ul className="space-y-t1 text-body text-muted">
            {detail.asset.boundaries.map((b, i) => (
              <li key={i} className="flex gap-t2">
                <span>·</span>
                <span>{b}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {detail.asset.value_order?.length ? (
        <section className="mt-t6" data-testid="pack-detail-value-order">
          <h3 className="text-body font-semibold mb-t2">{t("packs.valueOrder")}</h3>
          <div className="flex flex-wrap gap-t2">
            {detail.asset.value_order.map((v) => (
              <span key={v} className="text-caption px-t2 py-t1 rounded-pill border border-line">
                {v}
              </span>
            ))}
          </div>
        </section>
      ) : null}

      {detail.asset.patterns?.length ? (
        <section className="mt-t6" data-testid="pack-detail-patterns">
          <button
            onClick={() => setShowPatterns(!showPatterns)}
            className="text-body font-semibold"
          >
            {t("packs.patterns")} {showPatterns ? "▾" : "▸"}
          </button>
          {showPatterns && (
            <div className="mt-t2 space-y-t2">
              {detail.asset.patterns.map((p, i) => (
                <div key={i} className="rounded-tokmd border border-line bg-paper px-t3 py-t2">
                  <p className="text-caption text-faint">{p.name}</p>
                  <p className="text-body mt-t1">{p.text}</p>
                </div>
              ))}
            </div>
          )}
        </section>
      ) : null}

      {detail.measurement && (
        <section className="mt-t6" data-testid="pack-detail-measurement">
          <h3 className="text-body font-semibold mb-t2">{t("packs.measurement")}</h3>
          <div className="rounded-tokmd border border-line bg-paper px-t3 py-t2">
            <table className="w-full text-caption">
              <thead>
                <tr className="text-faint">
                  <th className="text-left py-t1 font-medium">{t("packs.measurementModels")}</th>
                  <th className="text-left py-t1 font-medium">{t("packs.measurementWith")}</th>
                  <th className="text-left py-t1 font-medium">{t("packs.measurementWithout")}</th>
                </tr>
              </thead>
              <tbody>
                {detail.measurement.models.map((m) => (
                  <tr key={m.name}>
                    <td className="py-t1">{m.name}</td>
                    <td>{m.with_kdna}</td>
                    <td>{m.without_kdna}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="text-caption text-faint mt-t2" data-testid="pack-detail-measurement-note">
              {t("packs.measurementNote")}
            </p>
            <p className="text-caption text-faint font-mono mt-t1" data-testid="pack-detail-suite-sha">
              {suiteLabel}
            </p>
          </div>
        </section>
      )}
    </>
  );
}

function BackButton({ onBack, label }: { onBack: () => void; label: string }) {
  return <PageBack label={label} onClick={onBack} testId="pack-detail-back"/>;
}
