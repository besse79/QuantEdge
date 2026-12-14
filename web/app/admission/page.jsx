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
  const {review:r, events:e, benchmark:b} = data || {};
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
      <details>
        <summary>Contrôle du benchmark européen</summary>
        {b ? <p>{b.symbol} au {b.as_of} · {b.primary_bars} séances Yahoo sur {b.sessions}. Séance du {b.day} fournie par {b.supplement}, clôture de {b.close.toFixed(2)} EUR. {b.matched_anchors} séances voisines concordantes. Réception le {stamp(b.observed_at)} à Paris, publication inconnue. Usage de recherche uniquement.</p>
           : <p>Contrôle indisponible.</p>}
      </details>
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
          <History key={revision+"-"+mode} id={x.id}/>
        </article>)}</div>
      <div className="review-controls">
        <button disabled={!page} onClick={() => setPage(page-1)}>Précédent</button>
        <span>{page+1} / {Math.max(1,Math.ceil(rows.length/12))}</span>
        <button disabled={(page+1)*12 >= rows.length} onClick={() => setPage(page+1)}>Suivant</button>
      </div>
    </>}
  </main>;
}

const operations = {
  split:"Fractionnement", reverse_split:"Regroupement", stock_dividend:"Distribution en actions",
  free_allocation:"Attribution gratuite", spinoff:"Scission", merger:"Fusion",
  spinoff_merger:"Scission puis fusion", spinoff_reverse:"Scission puis regroupement"
};
const states = {
  completed:"opération réalisée", amendment_effective:"modification effective",
  announced:"annonce seule", conditional:"sous conditions",
  issuer_page_review_no_local_copy:"page émetteur sans copie locale"
};
function Transformation({terms}) {
  if (!terms) return null;
  if (terms.apply_price_factor !== false || terms.post_shares !== false)
    return <p role="alert">Modalités non vérifiables</p>;
  return <div>
    <p><b>{operations[terms.operation]}</b> · {terms.terms_day} · {states[terms.terms_state] || "état non confirmé"}</p>
    <p>Facteur de prix du fournisseur {terms.provider_price_factor} · {terms.adjacent_scale_corroborated ? "échelle corroborée" : "échelle à vérifier"}</p>
    {terms.legs.length ? <ol>{terms.legs.map((leg,i) => <li key={i}>
      {operations[leg.operation]} · {leg.source && leg.source+" → "}{leg.target || "titre initial"} · {leg.ratio}
      {leg.time_et && " à "+leg.time_et+" (heure de New York)"}
    </li>)}</ol> : <p>Ratio documentaire {terms.terms_ratio}</p>}
    <small>Aucun ajustement supplémentaire ni mouvement de titres autorisé.</small>
  </div>;
}

function History({id}) {
  const [detail, setDetail] = useState(null);
  const [busy, setBusy] = useState(false);
  async function load() {
    if (detail) {setDetail(null); return;}
    setBusy(true);
    try {
      const response = await fetch("/api/admission/" + id, {cache:"no-store"});
      if (!response.ok) throw Error();
      setDetail(await response.json());
    } catch {setDetail({error:true});}
    finally {setBusy(false);}
  }
  const link = detail?.lineage;
  return <div className="qe-history">
    <button type="button" onClick={load} aria-expanded={!!detail} disabled={busy}>
      {busy ? "Lecture…" : detail ? "Fermer le dossier" : "Voir les opérations"}
    </button>
    {detail?.error && <p role="alert">Dossier indisponible.</p>}
    {detail?.events && <div>
      <p>Revue du {stamp(detail.as_of)} à Paris. Couverture non certifiée.</p>
      {link && <p><strong>{link.previous} → {link.current}</strong> le {link.transition} · {link.filings} dépôts · historiques séparés</p>}
      {!detail.events.length && <p>Aucune opération dans ce relevé.</p>}
      {detail.events.map((event,i) => <section key={i}>
        <strong>{event.effective} · {event.resolution}</strong>
        <Transformation terms={event.transformation} />
        {event.flags.includes("FOREIGN_IDENTITY") && <p>Autre émetteur · rejet</p>}
        <p>Annonce {event.announcement || "inconnue"} · Publication {event.published_at ? stamp(event.published_at) : "inconnue"}</p>
        <p>Observation disponible le {stamp(event.available_at)} · Preuves réunies le {stamp(event.evidence_at)} à Paris</p>
        <p>Date de paiement documentée {event.payment || "inconnue"}</p>
        <small>{event.flags.join(" · ")}</small>
      </section>)}
    </div>}
  </div>;
}
