"use client";
import {useEffect,useState} from "react";

const card={background:"#fff",border:"1px solid #dfe5ec",borderRadius:14,padding:20,boxShadow:"0 3px 14px #0f172a0a"};
const label={display:"block",fontSize:12,color:"#64748b",marginBottom:6};
const fmt=(x,n=2)=>x!=null&&x!==""&&Number.isFinite(Number(x))?(100*Number(x)).toFixed(n)+" %":"—";

export default function Scanner(){
 const [market,setMarket]=useState("XPAR"),[markets,setMarkets]=useState([]),[marketError,setMarketError]=useState(""),[report,setReport]=useState(null),[error,setError]=useState(""),[busy,setBusy]=useState(false),[scanMode,setScanMode]=useState("qualified"),[automatic,setAutomatic]=useState(null),[automaticError,setAutomaticError]=useState("");
 useEffect(()=>{fetch("/api/scan-markets",{cache:"no-store"}).then(async response=>{const body=await response.json();if(!response.ok||body.source!=="MarketDataHub"||body.scope!=="active_yahoo_equities_EUR_USD"||!Array.isArray(body.markets)||!body.markets.length)throw Error(body.detail||"Univers MKD indisponible");setMarkets(body.markets);setMarket(current=>body.markets.some(row=>row.mic===current)?current:body.markets[0].mic)}).catch(e=>setMarketError(e.message))},[]);
 useEffect(()=>{fetch("/api/scheduled-scan",{cache:"no-store"}).then(async response=>{const body=await response.json();if(!response.ok)throw Error(body.detail||"État automatique indisponible");setAutomatic(body)}).catch(e=>setAutomaticError(e.message))},[]);
 const [ledger,setLedger]=useState(null);
 useEffect(()=>{
  fetch("/api/paper",{cache:"no-store",signal:AbortSignal.timeout(6000)})
   .then(r=>r.ok?r.json():null)
   .then(p=>{if(p?.currency==="EUR" && Array.isArray(p.positions) && Array.isArray(p.recent_trades))setLedger(p)})
   .catch(()=>setLedger(null));
 },[]);
 async function run(mode){setBusy(true);setScanMode(mode);setError("");setReport(null);try{
  const path=mode==="observed"?"/api/research-scan":"/api/scan";
  const response=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({mic:market}),cache:"no-store"});
  const body=await response.json();if(!response.ok)throw Error(typeof body.detail==="string"?body.detail:"Scanner MKD indisponible");setReport(body);
 }catch(e){setError(e.message)}finally{setBusy(false)}}
 const ranked=report?.ranked||[],rejected=report?.rejected||[];
 const reasons=Object.entries(rejected.reduce((acc,row)=>{const k=row.reason_code||"other";acc[k]=(acc[k]||0)+1;return acc},{}));
 return <main style={{maxWidth:1120,margin:"28px auto",padding:"0 20px",color:"#172033"}}>
  <div style={{display:"flex",justifyContent:"space-between",alignItems:"start",gap:24,flexWrap:"wrap"}}>
   <div><p style={{margin:0,color:"#2563eb",fontWeight:700,fontSize:13,letterSpacing:1}}>QUANTEDGE · RESEARCH</p><h1 style={{fontSize:32,margin:"8px 0"}}>Scanner quantitatif</h1><p style={{color:"#64748b",margin:0,maxWidth:680}}>Analyse de la dernière séance complète via MarketDataHub. Le mode qualifié garde les contrôles stricts. Le mode recherche peut classer des historiques legacy ou staged complets, avec leur provenance et un avertissement visible; il n’alimente ni backtest ni portefeuille PAPER.</p></div>
   <a href="/research" style={{padding:"10px 14px",borderRadius:9,border:"1px solid #cbd5e1",color:"#1e293b",textDecoration:"none",fontWeight:600}}>Recherche unitaire →</a>
  </div>
  <div style={{...card,marginTop:24,display:"flex",alignItems:"end",gap:16,flexWrap:"wrap"}}>
   <label style={{minWidth:"min(260px,100%)",maxWidth:"100%"}}><span style={label}>Marché · univers EUR/USD actif MKD</span><select value={market} onChange={e=>setMarket(e.target.value)} disabled={!markets.length||busy} style={{width:"100%",padding:11,border:"1px solid #cbd5e1",borderRadius:8,background:"white"}}>{markets.map(row=><option key={row.mic} value={row.mic}>{row.mic} · {row.active_instruments} instrument(s) · {row.active_scan_candidates} candidat(s)</option>)}</select></label>
   <button onClick={()=>run("qualified")} disabled={busy||!markets.length} style={{padding:"12px 20px",border:0,borderRadius:8,background:busy||!markets.length?"#94a3b8":"#1d4ed8",color:"white",fontWeight:700,cursor:busy?"wait":"pointer"}}>{busy&&scanMode==="qualified"?"Analyse qualifiée…":"Scanner les données qualifiées"}</button>
   <button onClick={()=>run("observed")} disabled={busy||!markets.length} style={{padding:"12px 20px",border:"1px solid #d97706",borderRadius:8,background:busy?"#e2e8f0":"#fff7ed",color:"#9a3412",fontWeight:700,cursor:busy?"wait":"pointer"}}>{busy&&scanMode==="observed"?"Analyse recherche…":"Recherche non certifiée"}</button>
   <span style={{fontSize:12,color:"#64748b",paddingBottom:10}}>Source gratuite · Yahoo via MKD · EUR/USD · aucun ordre</span>
  </div>
  {marketError&&<p role="alert" style={{color:"#991b1b"}}>Univers de marché indisponible : {marketError}. Les scans restent désactivés tant que l’univers actif MKD ne se charge pas.</p>}
  <section aria-label="Dernier scan automatique" style={{...card,marginTop:14,borderColor:automatic?.status==="success"?"#bbf7d0":"#dfe5ec",background:automatic?.status==="success"?"#f0fdf4":"#f8fafc"}}>
   <div style={{display:"flex",justifyContent:"space-between",gap:16,flexWrap:"wrap"}}><div><b>Dernier scan automatique</b><p style={{margin:"5px 0 0",color:"#64748b",fontSize:13}}>{automaticError?"État du scheduler indisponible":automatic?.status==="not_run"?"Aucun scan quotidien enregistré":automatic?`${automatic.status} · ${automatic.date_utc||"date inconnue"} UTC · ${automatic.mode}`:"Chargement de l’état…"}</p></div>{automatic?.finished_at&&<span style={{fontSize:12,color:"#64748b"}}>Terminé : {automatic.finished_at}</span>}</div>
   <p>NO GO PAPER · recherche seule</p>
   {automatic?.status==="running"&&<p>Début {automatic.started_at} · résultat N/D, reçu final absent. Activité en cours non confirmée.</p>}
   {ledger?<details><summary>Registre · {ledger.cash??"N/D"} EUR disponibles · {ledger.positions.length} positions</summary>
    {ledger.positions.map((p,i)=><p key={i}>{p.symbol??p.instrument_id} · {p.quantity} · {p.quality_status}</p>)}
    {ledger.recent_trades.map((t,i)=><p key={i}>{t.executed_at} · {t.side} {t.quantity} × {t.symbol??t.instrument_id} à {t.price_eur??"N/D"} EUR · glissement {t.slippage_bps??"N/D"} pb · frais {t.fee_eur??"N/D"} EUR</p>)}
    {!ledger.recent_trades.length&&<p>Aucune exécution récente enregistrée</p>}
   </details>:<p>Registre N/D · réponse PAPER requise</p>}
   {automaticError&&<p role="alert" style={{margin:"8px 0 0",fontSize:13,color:"#991b1b"}}>{automaticError}</p>}
   {automatic?.status==="failed_closed"&&automatic.error&&<p role="alert" style={{margin:"8px 0 0",fontSize:13,color:"#991b1b"}}>{automatic.error}</p>}
   {automatic?.markets?.length>0&&<div style={{display:"flex",gap:8,flexWrap:"wrap",marginTop:10}}>{automatic.markets.map(row=><span key={row.mic} style={{padding:"6px 9px",borderRadius:7,background:"white",border:"1px solid #e2e8f0",fontSize:12}}><b>{row.mic}</b> · qualifié {row.ranked_count}/{row.unique_candidates} classés, {row.rejected_count} exclus{Object.entries(row.rejection_reasons||{}).map(([reason,count])=>` · ${reason}: ${count}`).join("")}{row.quality_statuses?.length?` · qualité: ${row.quality_statuses.join(", ")}`:""}{row.observed_research?` · recherche non certifiée ${row.observed_research.ranked_count}/${row.observed_research.unique_candidates} classés`:""}</span>)}</div>}
   {automatic?.mkd_report?.sha256&&<p style={{margin:"8px 0 0",fontSize:11,color:"#64748b"}}>Rapport MKD SHA-256 : <code style={{overflowWrap:"anywhere"}}>{automatic.mkd_report.sha256}</code></p>}
   {automatic&&<p style={{margin:"8px 0 0",fontSize:12,color:"#475569"}}>Ce traitement est en recherche seule : PAPER {automatic.paper_calls??"non renseigné"} appel(s), ledger {automatic.ledger_writes??"non renseigné"} écriture(s), exécution réelle désactivée.</p>}
  </section>
  {error&&<div role="alert" style={{...card,marginTop:16,borderColor:"#fca5a5",color:"#991b1b"}}><b>Scanner indisponible</b><p style={{marginBottom:0}}>{error}</p></div>}
  {report&&<section style={{marginTop:20}}>
   <div style={{...card,background:ranked.length?"#f0fdf4":"#fff7ed",borderColor:ranked.length?"#bbf7d0":"#fed7aa"}}>
    <div style={{display:"flex",justifyContent:"space-between",gap:20,flexWrap:"wrap"}}><div><b style={{color:ranked.length?"#166534":"#9a3412"}}>{ranked.length?"Analyse MKD terminée":"Aucun classement admissible"}</b><p style={{margin:"6px 0 0",color:"#475569"}}>Séance {report.end} · {report.market} · fenêtre historique jusqu’à 3 ans · source {report.source}</p></div><div style={{textAlign:"right",fontSize:12,color:"#64748b"}}>Mode : <b>{report.scanner_mode}</b><br/>PAPER : <b>non autorisé par ce scanner</b></div></div>
    {report.research_only&&<p role="note" style={{margin:"14px 0 0",padding:12,borderRadius:8,background:"#fffbeb",color:"#92400e"}}>{report.research_warning} Vérification des séances : {report.ranked?.[0]?.signal_provenance?.bar_count??0} barres pour la première ligne classée; chaque instrument dispose d’une empreinte de provenance distincte.</p>}
    {!ranked.length&&<p style={{margin:"14px 0 0",color:"#7c2d12"}}>Aucun instrument n’a franchi les contrôles de complétude et de provenance. Aucun score n’est fabriqué et aucune donnée n’est promue.</p>}
   </div>
   <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(170px,1fr))",gap:12,marginTop:14}}>
    {[["Instruments examinés",report.unique_candidates??0],["Classés",ranked.length],["Exclus",rejected.length],["Snapshot UTC",report.as_of||"—"]].map(([title,value])=><div key={title} style={card}><span style={label}>{title}</span><b style={{fontSize:20}}>{value}</b></div>)}
   </div>
   {reasons.length>0&&<div style={{...card,marginTop:14}}><h2 style={{fontSize:17,marginTop:0}}>Motifs des exclusions</h2><div style={{display:"flex",gap:10,flexWrap:"wrap"}}>{reasons.map(([key,count])=><span key={key} style={{background:"#f1f5f9",padding:"7px 10px",borderRadius:8,fontSize:13}}><b>{count}</b> {key}</span>)}</div><details style={{marginTop:14}}><summary style={{cursor:"pointer",fontWeight:600}}>Détails par instrument</summary><div style={{overflowX:"auto",marginTop:10}}><table style={{width:"100%",borderCollapse:"collapse",fontSize:13}}><thead><tr>{["Identifiant","Qualité","Motif"].map(x=><th key={x} style={{textAlign:"left",padding:9,borderBottom:"1px solid #e2e8f0"}}>{x}</th>)}</tr></thead><tbody>{rejected.map((r,i)=><tr key={i}><td style={{padding:9,borderBottom:"1px solid #f1f5f9"}}>{r.instrument_id}</td><td style={{padding:9,borderBottom:"1px solid #f1f5f9"}}>{r.quality_status||"—"}</td><td style={{padding:9,borderBottom:"1px solid #f1f5f9"}}>{r.reason_code}: {r.reason}</td></tr>)}</tbody></table></div></details></div>}
   {ranked.length>0&&<div style={{...card,marginTop:14,overflowX:"auto"}}><h2 style={{fontSize:17,marginTop:0}}>Classement factoriel</h2><p style={{fontSize:12,color:"#64748b"}}>Momentum 12–1 mois, tendance 50/200, volatilité 63 séances et drawdown 252 séances. Le classement reste recherche seule; une source non certifiée n'autorise ni backtest historique ni simulation PAPER.</p><table style={{width:"100%",borderCollapse:"collapse",fontSize:13}}><thead><tr>{["Rang","Instrument","Devise","Momentum","Tendance","Volatilité","Drawdown","Qualité","Provenance SHA-256","Candidat recherche"].map(x=><th key={x} style={{textAlign:"left",padding:9,borderBottom:"1px solid #cbd5e1"}}>{x}</th>)}</tr></thead><tbody>{ranked.map((r,i)=><tr key={r.instrument_id}><td style={{padding:9,borderBottom:"1px solid #f1f5f9"}}>{i+1}</td><td style={{padding:9,borderBottom:"1px solid #f1f5f9",fontFamily:"monospace"}}>{r.instrument_id}</td><td style={{padding:9,borderBottom:"1px solid #f1f5f9"}}>{r.currency}</td><td style={{padding:9,borderBottom:"1px solid #f1f5f9"}}>{fmt(r.momentum)}</td><td style={{padding:9,borderBottom:"1px solid #f1f5f9"}}>{fmt(r.trend_50_200)}</td><td style={{padding:9,borderBottom:"1px solid #f1f5f9"}}>{fmt(r.annualized_volatility_63d)}</td><td style={{padding:9,borderBottom:"1px solid #f1f5f9"}}>{fmt(r.max_drawdown_252d)}</td><td style={{padding:9,borderBottom:"1px solid #f1f5f9"}}>{r.quality_status} {r.quality_status_counts&&JSON.stringify(r.quality_status_counts)}</td><td style={{padding:9,borderBottom:"1px solid #f1f5f9",fontFamily:"monospace",fontSize:11}}>{r.signal_provenance?.sha256||"—"}</td><td style={{padding:9,borderBottom:"1px solid #f1f5f9"}}>{r.research_candidate?"Oui":"Non"}</td></tr>)}</tbody></table></div>}
  </section>}
 </main>
}
