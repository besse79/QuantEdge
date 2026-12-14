"use client";
import {useState} from "react";
const box={background:"#fff",border:"1px solid #dfe5ec",borderRadius:14,padding:20,boxShadow:"0 3px 14px #0f172a0a"};
export default function PortfolioBacktest(){
 const [result,setResult]=useState(null),[error,setError]=useState(""),[busy,setBusy]=useState(false);
 async function submit(event){event.preventDefault();setBusy(true);setError("");setResult(null);
  const form=new FormData(event.currentTarget),body=Object.fromEntries(form);
  body.fractional=form.has("fractional");
  for(const key of ["initial_cash","max_positions","max_position_weight","fee_per_order","slippage_bps"])body[key]=Number(body[key]);
  try{const response=await fetch("/api/portfolio-backtest",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});const data=await response.json();if(!response.ok)throw Error(data.detail||"Requête refusée");setResult(data)}catch(e){setError(e.message)}finally{setBusy(false)}
 }
 return <main style={{maxWidth:1050,margin:"28px auto",padding:"0 20px",color:"#172033"}}>
  <p style={{margin:0,color:"#2563eb",fontWeight:700,fontSize:13,letterSpacing:1}}>QUANTEDGE · RESEARCH</p>
  <h1 style={{fontSize:32,margin:"8px 0"}}>Backtest portefeuille multi-actifs</h1>
  <p style={{color:"#64748b",maxWidth:760}}>Le moteur point-in-time et les paramètres sont prêts. Cette API n’exécute aucun ordre et n’écrit pas en base. La recette reste bloquée tant que des snapshots d’univers historiques complets ne sont pas disponibles.</p>
  <form onSubmit={submit} style={{...box,display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(190px,1fr))",gap:16,alignItems:"end"}}>
   <label>Marché<select name="mic" defaultValue="XPAR" style={{display:"block",width:"100%",padding:10,marginTop:6}}>{["XPAR","XNYS","XNAS","XAMS","XBRU","XLIS"].map(x=><option key={x}>{x}</option>)}</select></label>
   <label>Début<input name="start" type="date" required style={{display:"block",width:"100%",padding:9,marginTop:6}}/></label>
   <label>Fin<input name="end" type="date" required style={{display:"block",width:"100%",padding:9,marginTop:6}}/></label>
   <label>Capital initial (€)<input name="initial_cash" type="number" readOnly step="0.01" defaultValue="500" style={{display:"block",width:"100%",padding:9,marginTop:6}}/></label>
   <label>Positions max.<input name="max_positions" type="number" min="1" max="5" defaultValue="5" style={{display:"block",width:"100%",padding:9,marginTop:6}}/></label>
   <label>Poids max. par titre<input name="max_position_weight" type="number" min="0.01" max="0.20" step="0.01" defaultValue="0.20" style={{display:"block",width:"100%",padding:9,marginTop:6}}/></label>
   <label>Frais par ordre (€)<input name="fee_per_order" type="number" min="0" max="1000" step="0.01" defaultValue="0" style={{display:"block",width:"100%",padding:9,marginTop:6}}/></label>
   <label>Slippage (points de base)<input name="slippage_bps" type="number" min="0" max="10000" step="1" defaultValue="0" style={{display:"block",width:"100%",padding:9,marginTop:6}}/></label>
   <label><input type="checkbox" name="fractional"/> Quantités fractionnées</label>
   <button disabled={busy} style={{padding:12,border:0,borderRadius:8,background:busy?"#94a3b8":"#1d4ed8",color:"white",fontWeight:700}}>{busy?"Vérification…":"Lancer le backtest"}</button>
  </form>
  {error&&<div role="alert" style={{...box,marginTop:14,color:"#991b1b"}}>{error}</div>}
  {result?.status==="EXPLORATORY" && result.metrics && Array.isArray(result.trades)
   ? <section style={{...box,marginTop:16}}>
      <h2>Simulation exploratoire</h2>
      <p>{result.sessions_requested} séances · {result.trades.length} exécutions simulées · PAPER désactivé</p>
      <p>Rendement net {(100*result.metrics.total_return).toFixed(2)} % · Drawdown maximal {(100*result.metrics.max_drawdown).toFixed(2)} %</p>
      <p>Frais {result.metrics.fees_eur.toFixed(2)} € · Glissement {result.metrics.slippage_eur.toFixed(2)} € · Rotation {result.metrics.turnover.toFixed(2)} ×</p>
      <p style={{overflowWrap:"anywhere"}}>Archive SHA-256 {result.archive_sha256}</p>
     </section>
   : result && <section style={{...box,marginTop:16,borderColor:"#fed7aa",background:"#fff7ed"}}>
      <b style={{color:"#9a3412"}}>NO GO · données requises indisponibles</b>
      <p>{result.detail}</p><p>{result.sessions_requested} séances demandées. Transactions et performance indisponibles.</p>
     </section>}
 </main>
}
