"use client";
import {useEffect, useState} from "react";

const labels = {
  ADJUSTMENT_UNRESOLVED:"Base d’ajustement à vérifier",
  EVENT_COVERAGE_UNPROVEN:"Couverture des opérations à prouver",
  SOURCE_NOT_APPROVED:"Source à approuver",
  NO_PIT:"Disponibilité historique non établie",
  RANK_UNCERTAIN:"Classement incertain",
  UNAPPROVED_MEMBERSHIP:"Composition à approuver",
  UNREPRESENTED_STRATUM:"Groupe sans titre qualifié",
};
const label = key => labels[key] || key;
const stamp = date => new Date(date).toLocaleString("fr-FR", {timeZone:"Europe/Paris"});

export default function Admission() {
  const [mode, setMode] = useState("prospective");
  const [data, setData] = useState(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("");
  const [page, setPage] = useState(0);
  const [revision, refresh] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/admission?mode=" + mode, {cache:"no-store", signal:controller.signal})
      .then(async r => {if (!r.ok) throw Error(); return r.json()})
      .then(body => {if (!controller.signal.aborted) setData(body)})
      .catch(() => {if (!controller.signal.aborted) setData({error:true})});
    return () => controller.abort();
  }, [mode, revision]);
  function reload(next) {
    setMode(next); setData(null); setPage(0); setFilter(""); refresh(i => i+1);
  }
  const {review:r, events:e} = data || {};
  const rows = r?.instruments.filter(x =>
    [x.symbol,x.id,x.mic,x.currency,x.sector].join(" ").toLowerCase().includes(query.trim().toLowerCase())
    && (!filter || x.data.includes(filter))) || [];
  return <main className="qe-paper-page review">
    <h1>Admission des instruments</h1>
    <p>Lecture seule · Exécution PAPER désactivée</p>
    <div className="review-controls">
      <label>Usage<select value={mode} onChange={ev => reload(ev.target.value)}>
        <option value="prospective">PAPER prospectif</option>
        <option value="historical">Backtest historique</option>
      </select></label>
      <button onClick={() => reload(mode)} disabled={!data}>Actualiser</button>
    </div>
    {!data && <p role="status">Lecture des preuves…</p>}
    {data?.error && <p role="alert">Preuves indisponibles ou incohérentes.</p>}
    {r && <>
      <h2>Univers du {r.as_of}</h2>
      <p>{r.origin === "archive" ? "Archive épinglée" : "Contrôle programmé"} · Vérifié le {stamp(r.checked_at)} à Paris</p>
      <section className="qe-paper-summary">
        <article><span>Étudiés</span><strong>{r.studied}</strong></article>
        <article><span>Recherche</span><strong>{r.research}</strong></article>
        <article><span>Admissibles</span><strong>{r.individual}</strong></article>
      </section>
      <details><summary>Blocages globaux et empreintes</summary>
        <ul>{r.global_blocks.map(k => <li key={k}>{label(k)}</li>)}</ul>
        <p>Rapport SHA-256 <code>{r.report_sha256}</code></p>
        <p>Composition SHA-256 <code>{r.reference_sha256}</code></p>
      </details>
      <h2>Opérations sur titres</h2>
      {e ? <p>{e.total} dossiers au {stamp(e.as_of)} à Paris, dont {e.counts.EXACT || 0} concordances exactes et {e.counts.THREE_DECIMAL_CANDIDATE || 0} rapprochements possibles par arrondi. Aucun crédit ni ajustement autorisé.</p>
         : <p role="alert">Registre indisponible.</p>}
      <h2>Motifs par instrument</h2>
      <div className="review-controls">
        <label>Recherche<input type="search" placeholder="Symbole, place, secteur" value={query} onChange={ev => {setQuery(ev.target.value); setPage(0)}} /></label>
        <label>Motif<select value={filter} onChange={ev => {setFilter(ev.target.value); setPage(0)}}>
          <option value="">Tous les motifs</option>
          {Object.entries(r.exclusions).map(([k,n]) => <option value={k} key={k}>{label(k)} ({n})</option>)}
        </select></label>
      </div>
      <p role="status">{rows.length} résultat(s)</p>
      <div className="review-list">{rows.slice(page*12, page*12+12).map(x =>
        <article key={x.id}>
          <strong>{x.symbol || x.id} · {x.mic} · {x.currency}</strong>
          <p>{x.sector || "Secteur inconnu"}</p>
          <p>{x.data.map(label).join(" · ")}</p>
          <small>{x.mkd550 == null ? "Historique non évalué" : x.mkd550 ? "550 jours couverts" : "Historique incomplet sur 550 jours"}</small>
        </article>)}</div>
      <div className="review-controls">
        <button disabled={!page} onClick={() => setPage(page-1)}>Précédent</button>
        <span>{page+1} / {Math.max(1,Math.ceil(rows.length/12))}</span>
        <button disabled={(page+1)*12 >= rows.length} onClick={() => setPage(page+1)}>Suivant</button>
      </div>
    </>}
  </main>;
}
