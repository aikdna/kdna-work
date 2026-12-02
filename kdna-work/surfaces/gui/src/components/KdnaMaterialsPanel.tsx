import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  kdnaNotesFeishuFetch,
  kdnaNotesFeishuSearch,
  kdnaNotesFeishuStatus,
  kdnaNotesObsidianRead,
  kdnaNotesObsidianSearch,
  kdnaNotesObsidianVaults,
  type KdnaObsidianSearchHit,
  type KdnaObsidianVault,
} from "../api";
import { BADGE, BADGE_TONES, BTN, BTN_ACCENT, CARD, HINT, INPUT, LABEL, T_BODY, T_CAPTION } from "./kdna-ui";

// Wave 7 materials panel — pull judgment raw material from the user's note
// apps (Obsidian vault via direct filesystem, Feishu docs via the official
// lark-cli). Read-only: notes are source material, never written back.
// Staged materials are handed to the create form, which includes them (capped)
// when requesting an AI draft. Missing vault / CLI / auth surfaces as an
// actionable hint, never as a fake empty state.

export interface StagedMaterial {
  source: "obsidian" | "feishu";
  title: string;
  content: string;
}

interface Props {
  materials: StagedMaterial[];
  onChange: (next: StagedMaterial[]) => void;
}

export function KdnaMaterialsPanel({ materials, onChange }: Props) {
  const { t } = useTranslation();
  const [tab, setTab] = useState<"obsidian" | "feishu">("obsidian");

  // Obsidian state
  const [vaults, setVaults] = useState<KdnaObsidianVault[] | null>(null);
  const [vault, setVault] = useState("");
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<KdnaObsidianSearchHit[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [obsidianError, setObsidianError] = useState<string | null>(null);

  // Feishu state
  const [feishuReady, setFeishuReady] = useState<boolean | null>(null);
  const [feishuDoc, setFeishuDoc] = useState("");
  const [fetching, setFetching] = useState(false);
  const [feishuError, setFeishuError] = useState<string | null>(null);
  const [feishuQuery, setFeishuQuery] = useState("");
  const [feishuHits, setFeishuHits] = useState<{ title: string; ref: string }[] | null>(null);
  const [feishuSearching, setFeishuSearching] = useState(false);

  useEffect(() => {
    kdnaNotesObsidianVaults()
      .then((r) => {
        const found = (r.vaults ?? []).filter((v) => v.exists);
        setVaults(found);
        if (found.length > 0 && !vault) setVault(found[0].path);
      })
      .catch(() => setVaults([]));
    kdnaNotesFeishuStatus()
      .then((r) => setFeishuReady(Boolean(r.installed)))
      .catch(() => setFeishuReady(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const staged = new Set(materials.map((m) => `${m.source}:${m.title}`));

  const addMaterial = (m: StagedMaterial) => {
    if (staged.has(`${m.source}:${m.title}`)) return;
    onChange([...materials, m]);
  };

  const removeMaterial = (m: StagedMaterial) => {
    onChange(materials.filter((x) => !(x.source === m.source && x.title === m.title)));
  };

  const handleSearch = async () => {
    if (!vault || !query.trim() || searching) return;
    setSearching(true);
    setObsidianError(null);
    try {
      const r = await kdnaNotesObsidianSearch(vault, query.trim());
      if (r.ok) setHits(r.hits ?? []);
      else setObsidianError(r.error || t("create.materialsLoadFailed"));
    } catch {
      setObsidianError(t("create.materialsLoadFailed"));
    } finally {
      setSearching(false);
    }
  };

  const handleAddNote = async (path: string) => {
    try {
      const r = await kdnaNotesObsidianRead(vault, path);
      if (r.ok && r.content) addMaterial({ source: "obsidian", title: r.path || path, content: r.content });
      else setObsidianError(r.error || t("create.materialsLoadFailed"));
    } catch {
      setObsidianError(t("create.materialsLoadFailed"));
    }
  };

  const handleFetchFeishu = async () => {
    if (!feishuDoc.trim() || fetching) return;
    setFetching(true);
    setFeishuError(null);
    try {
      const r = await kdnaNotesFeishuFetch(feishuDoc.trim());
      const body = typeof r.json === "object" && r.json !== null
        ? JSON.stringify(r.json)
        : r.stdout || "";
      if (r.ok && body) {
        const title = feishuDoc.trim().slice(0, 60);
        addMaterial({ source: "feishu", title, content: body.slice(0, 12000) });
        setFeishuDoc("");
      } else {
        setFeishuError(r.error || t("create.materialsLoadFailed"));
      }
    } catch {
      setFeishuError(t("create.materialsLoadFailed"));
    } finally {
      setFetching(false);
    }
  };

  // Defensive parse of lark-cli drive +search output: the exact JSON shape
  // depends on the server version, so walk for the first object array and
  // pick well-known title/token fields. Never invent hits.
  const parseFeishuHits = (payload: unknown): { title: string; ref: string }[] => {
    const titleKeys = ["title", "docs_title", "name"];
    const refKeys = ["docs_token", "token", "url", "docs_url", "obj_token"];
    const walk = (node: unknown): { title: string; ref: string }[] => {
      if (Array.isArray(node)) {
        if (node.length > 0 && typeof node[0] === "object" && node[0] !== null) {
          const out: { title: string; ref: string }[] = [];
          for (const item of node as Record<string, unknown>[]) {
            const title = titleKeys.map((k) => item[k]).find((v) => typeof v === "string" && v);
            const ref = refKeys.map((k) => item[k]).find((v) => typeof v === "string" && v);
            if (typeof title === "string" && typeof ref === "string") out.push({ title, ref });
          }
          if (out.length > 0) return out;
        }
        return [];
      }
      if (typeof node === "object" && node !== null) {
        for (const v of Object.values(node as Record<string, unknown>)) {
          const found = walk(v);
          if (found.length > 0) return found;
        }
      }
      return [];
    };
    return walk(payload);
  };

  const handleFeishuSearch = async () => {
    if (!feishuQuery.trim() || feishuSearching) return;
    setFeishuSearching(true);
    setFeishuError(null);
    try {
      const r = await kdnaNotesFeishuSearch(feishuQuery.trim());
      if (r.ok) {
        setFeishuHits(parseFeishuHits(r.json));
      } else {
        setFeishuError(r.error || t("create.materialsLoadFailed"));
      }
    } catch {
      setFeishuError(t("create.materialsLoadFailed"));
    } finally {
      setFeishuSearching(false);
    }
  };

  return (
    <div className={`${CARD} p-4`}>
      <div className="flex items-baseline gap-2">
        <span className={LABEL}>{t("create.materialsTitle")}</span>
        <span className={T_CAPTION + " text-muted"}>{t("create.materialsOptional")}</span>
      </div>
      <p className={HINT}>{t("create.materialsHelp")}</p>

      <div className="flex gap-2 mt-3">
        {(["obsidian", "feishu"] as const).map((k) => (
          <button
            key={k}
            type="button"
            className={tab === k ? BTN_ACCENT : BTN}
            onClick={() => setTab(k)}
          >
            {k === "obsidian" ? t("create.materialsObsidian") : t("create.materialsFeishu")}
          </button>
        ))}
      </div>

      {tab === "obsidian" && (
        <div className="mt-3">
          {vaults === null ? null : vaults.length === 0 ? (
            <p className={T_CAPTION + " text-muted"}>{t("create.materialsNoVaults")}</p>
          ) : (
            <>
              <select
                className={INPUT}
                value={vault}
                onChange={(e) => setVault(e.target.value)}
                aria-label={t("create.materialsPickVault")}
              >
                {vaults.map((v) => (
                  <option key={v.path} value={v.path}>
                    {v.name}
                  </option>
                ))}
              </select>
              <div className="flex gap-2 mt-2">
                <input
                  className={INPUT}
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && handleSearch()}
                  placeholder={t("create.materialsSearchPlaceholder")}
                />
                <button type="button" className={BTN_ACCENT} onClick={handleSearch} disabled={searching}>
                  {searching ? t("create.materialsSearching") : t("create.materialsSearch")}
                </button>
              </div>
              {obsidianError && <p className={T_CAPTION + " text-danger mt-1"}>{obsidianError}</p>}
              {hits !== null && (
                <ul className="mt-2 space-y-1">
                  {hits.length === 0 && (
                    <li className={T_CAPTION + " text-muted"}>{t("create.materialsNoHits")}</li>
                  )}
                  {hits.map((h) => {
                    const key = `obsidian:${h.path}`;
                    const isStaged = staged.has(key);
                    return (
                      <li key={h.path} className="flex items-center justify-between gap-2">
                        <span className={T_BODY + " truncate"} title={h.path}>
                          {h.path}
                        </span>
                        <button
                          type="button"
                          className={BTN}
                          disabled={isStaged}
                          onClick={() => handleAddNote(h.path)}
                        >
                          {isStaged ? t("create.materialsAdded") : t("create.materialsAdd")}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </>
          )}
        </div>
      )}

      {tab === "feishu" && (
        <div className="mt-3">
          {feishuReady === false ? (
            <p className={T_CAPTION + " text-muted"}>{t("create.materialsFeishuNotReady")}</p>
          ) : (
            <>
              <div className="flex gap-2">
                <input
                  className={INPUT}
                  value={feishuQuery}
                  onChange={(e) => setFeishuQuery(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && handleFeishuSearch()}
                  placeholder={t("create.materialsFeishuSearchPlaceholder")}
                />
                <button type="button" className={BTN} onClick={handleFeishuSearch} disabled={feishuSearching}>
                  {feishuSearching ? t("create.materialsSearching") : t("create.materialsSearch")}
                </button>
              </div>
              {feishuHits !== null && (
                <ul className="mt-2 space-y-1">
                  {feishuHits.length === 0 && (
                    <li className={T_CAPTION + " text-muted"}>{t("create.materialsNoHits")}</li>
                  )}
                  {feishuHits.map((h) => {
                    const key = `feishu:${h.title}`;
                    const isStaged = staged.has(key);
                    return (
                      <li key={h.ref} className="flex items-center justify-between gap-2">
                        <span className={T_BODY + " truncate"} title={h.title}>
                          {h.title}
                        </span>
                        <button
                          type="button"
                          className={BTN}
                          disabled={isStaged || fetching}
                          onClick={() => {
                            setFeishuDoc(h.ref);
                            void (async () => {
                              setFetching(true);
                              setFeishuError(null);
                              try {
                                const r = await kdnaNotesFeishuFetch(h.ref);
                                const body = typeof r.json === "object" && r.json !== null
                                  ? JSON.stringify(r.json)
                                  : r.stdout || "";
                                if (r.ok && body) {
                                  addMaterial({ source: "feishu", title: h.title, content: body.slice(0, 12000) });
                                } else {
                                  setFeishuError(r.error || t("create.materialsLoadFailed"));
                                }
                              } catch {
                                setFeishuError(t("create.materialsLoadFailed"));
                              } finally {
                                setFetching(false);
                              }
                            })();
                          }}
                        >
                          {isStaged ? t("create.materialsAdded") : t("create.materialsAdd")}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
              <div className="flex gap-2 mt-2">
                <input
                  className={INPUT}
                  value={feishuDoc}
                  onChange={(e) => setFeishuDoc(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && handleFetchFeishu()}
                  placeholder={t("create.materialsFeishuPlaceholder")}
                />
                <button type="button" className={BTN_ACCENT} onClick={handleFetchFeishu} disabled={fetching}>
                  {fetching ? t("create.materialsFetching") : t("create.materialsFetch")}
                </button>
              </div>
            </>
          )}
          {feishuError && <p className={T_CAPTION + " text-danger mt-1"}>{feishuError}</p>}
        </div>
      )}

      {materials.length > 0 && (
        <div className="mt-3">
          <div className="flex items-center gap-2">
            <span className={LABEL}>{t("create.materialsStaged", { count: materials.length })}</span>
          </div>
          <ul className="mt-1 space-y-1">
            {materials.map((m) => (
              <li key={`${m.source}:${m.title}`} className="flex items-center justify-between gap-2">
                <span className={T_BODY + " truncate"}>
                  <span className={`${BADGE} ${BADGE_TONES.neutral} mr-1`}>
                    {m.source === "obsidian" ? "Obsidian" : "飞书"}
                  </span>
                  {m.title}
                </span>
                <button type="button" className={BTN} onClick={() => removeMaterial(m)}>
                  {t("create.materialsRemove")}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
