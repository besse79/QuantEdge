"use client";
import {useEffect,useState} from "react";
function Review({review}) {
 const reasons = {
  ADJUSTMENT_UNRESOLVED: "Base d’ajustement non établie",
  EVENT_COVERAGE_UNPROVEN: "Historique des opérations sur titres incomplet",
  SOURCE_NOT_APPROVED: "Source non approuvée",
 };
 const valid = review?.mode === "prospective" && review.execution_authorized === false &&
   Number.isInteger(review.individual) && Number.isInteger(review.studied) &&
   review.individual >= 0 && review.individual <= review.studied && review.dated_snapshot === true;
 return <section className="qe-gate">
  <h2>Admission des titres</h2>
  {!valid ? <p>Revue indisponible. Aucune autorisation déduite.</p> : <>
   <p>Séance du {review.as_of} · {review.individual} sur {review.studied} admissibles.</p>
   {review.state === "UNIVERSE_INSUFFICIENT" && <strong>Univers insuffisant pour constituer le portefeuille.</strong>}
   <ul>{Object.entries(review.exclusions || {}).filter(([,n])=>Number.isInteger(n) && n>0)
    .map(([key,n])=><li key={key}>{reasons[key] || key} · {n}</li>)}</ul>
   <small>Plusieurs motifs peuvent concerner un même titre.</small>
  </>}
  <p><a href="/admission">Voir les contrôles et les preuves</a></p>
 </section>;
}
export default function Paper(){
 const [review,setReview]=useState(null);
 const [valuation,setValuation]=useState(null);const [account,setAccount]=useState(null),[error,setError]=useState(""),[busy,setBusy]=useState(false);
 async function refresh(){setBusy(true);setReview(null);
 const decision = fetch("/api/admission",{cache:"no-store",signal:AbortSignal.timeout(12000)})
  .then(r=>r.ok?r.json():null).then(d=>d?.review || null).catch(()=>null);
 setError("");setAccount(null);setValuation(null);try{const r=await fetch("/api/paper",{cache:"no-store"});const data=await r.json();if(!r.ok)throw Error(data.detail||"Portefeuille indisponible");setAccount(data);const v=await fetch("/api/paper/valuation",{cache:"no-store"});if(v.ok)setValuation(await v.json())}catch(e){setError(e.message)}finally{setReview(await decision);setBusy(false)}}
 useEffect(()=>{refresh()},[]);
 return <main className="qe-paper-page"><nav className="qe-page-links"><a href="/scanner">Scanner</a><a href="/portfolio">Backtest portefeuille</a><a href="/research">Recherche unitaire</a></nav><h1>Portefeuille PAPER</h1><p>Consultation uniquement — exécution désactivée.</p><button disabled={busy} onClick={refresh}>Actualiser</button>{error&&<p role="alert">{error}</p>}{account&&<>{account.data_warning&&<p role="status">{account.data_warning}</p>}{account.latest_mark?.simulation_warning&&<p role="status">Marque {account.latest_mark.mark_date} : {account.latest_mark.simulation_warning}</p>}<section className="qe-paper-summary"><article><span>Liquidités</span><strong>{Number(account.cash).toFixed(2)} EUR</strong></article><article><span>Valorisation</span><strong>{valuation?.complete?Number(valuation.equity_eur).toFixed(2)+" EUR":"Indisponible"}</strong></article><article><span>Positions ouvertes</span><strong>{account.positions.length}</strong></article></section>{valuation?.unpriced?.map(p=><p key={p.instrument_id}>{p.instrument_id} : {p.reason}</p>)}<Review review={review}/><h2>Positions</h2>{account.positions.length===0?<p>Aucune position.</p>:<table><thead><tr><th>Instrument</th><th>Quantité</th><th>Qualité des données</th></tr></thead><tbody>{account.positions.map(p=><tr key={p.instrument_id}><td>{p.instrument_id}</td><td>{p.quantity}</td><td>{p.quality_status||"Provenance historique indisponible"}{p.simulation_warning&&<p role="status">{p.simulation_warning}</p>}</td></tr>)}</tbody></table>}<h2>Ordres PAPER en attente</h2>{!account.pending_orders?.length?<p>Aucun ordre en attente.</p>:<table><thead><tr><th>Instrument</th><th>Sens</th><th>Quantité</th><th>Prochaine séance</th><th>Qualité</th></tr></thead><tbody>{account.pending_orders.map(order=><tr key={order.order_id}><td>{order.instrument_id}</td><td>{order.side}</td><td>{order.quantity}</td><td>{order.execution_session}</td><td>{order.quality_status}{order.simulation_warning&&<p role="status">{order.simulation_warning}</p>}</td></tr>)}</tbody></table>}<h2>Historique PAPER (50 derniers événements)</h2>{!account.recent_trades?.length?<p>Aucun événement enregistré.</p>:<table><thead><tr><th>Date d'exécution simulée</th><th>Instrument</th><th>Sens</th><th>Quantité</th><th>Qualité</th></tr></thead><tbody>{account.recent_trades.map(trade=><tr key={trade.event_id}><td>{trade.executed_at}</td><td>{trade.instrument_id}</td><td>{trade.side}</td><td>{trade.quantity}</td><td>{trade.quality_status}{trade.simulation_warning&&<p role="status">{trade.simulation_warning}</p>}</td></tr>)}</tbody></table>}</>}</main>
}
