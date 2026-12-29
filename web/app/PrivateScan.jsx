'use client'
import {useEffect,useRef} from 'react'
export default function PrivateScan(){
  const ref=useRef(null)
  useEffect(()=>mount(ref.current),[])
  return <div ref={ref}/>
}
function mount(host) {
  const root = host.shadowRoot || host.attachShadow({mode:'open'})
  root.innerHTML = `<style>
  details{background:#10273b;color:#f5fbff;font:15px/1.5 system-ui;padding:14px 5%;overflow-wrap:anywhere}
  summary,button,select{cursor:pointer;font:inherit}
  summary{color:#8ce6d4;font-weight:650}
  select,button{padding:7px;margin:4px;border-radius:6px;border:0;background:#e4f6fb;color:#10273b}
  section{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:10px;margin:12px 0}
  article{background:#1b394f;padding:14px;border-radius:8px;min-width:0}
  b{color:#8ce6d4;display:block;margin-bottom:6px}
  p{margin:5px 0}small{color:#b4cfe0}
  </style><details><summary>QE · Recherche privée · hors PAPER</summary>
  <p>Exploratoire · non homologué · 500 € initiaux · NO GO PAPER</p>
  <button>Actualiser</button><select aria-label="Séance" hidden></select>
  <div aria-live="polite"></div></details>`
  const select=root.querySelector('select'), out=root.querySelector('div')
  const button=root.querySelector('button')
  function add(parent,tag,text){
    const node=document.createElement(tag)
    node.textContent=text
    parent.append(node)
    return node
  }
  function describe(value){
    if(value===null)return 'N/D'
    if(typeof value==='number')return value.toLocaleString('fr-FR',{maximumFractionDigits:6})
    if(typeof value!=='object')return String(value)
    return Object.entries(value).map(([k,v])=>k+' = '+describe(v)).join(' · ') || 'Aucun'
  }
  async function load(){
    const previous=select.selectedOptions[0]?.textContent.slice(0,10)
    button.disabled=true
    select.hidden=true
    select.replaceChildren()
    out.textContent='Chargement…'
    try {
      const response=await fetch('/api/private-scan',{cache:'no-store'})
      if(!response.ok)throw Error()
      const data=await response.json()
      if(data.empty){out.textContent='N/D · aucune séance publiée';return}
      const rows=data.trace.slice().reverse()
      for(const row of rows)add(select,'option',row.date+(row.orders.length?' · Exécution':''))
      const index=rows.findIndex(row=>row.date===previous)
      if(index>=0)select.selectedIndex=index
      select.hidden=false
      select.onchange=()=>{
        try {
          const row=rows[select.selectedIndex], a=row.account
          out.replaceChildren()
          const blocked=Object.values(row.notes).some(v=>String(v).startsWith('blocked'))
          add(out,'p',blocked?'Données dégradées · exclusions à examiner':'Simulation au '+row.date)
          const cards=add(out,'section','')
          function card(title,obj){
            const box=add(cards,'article','')
            add(box,'b',title)
            for(const [k,v] of Object.entries(obj))add(box,'p',k+' • '+describe(v))
            if(!Object.keys(obj).length)add(box,'p','Aucun')
          }
          card('Performance cumulée',{'Valeur €':a.nav,'Net %':(a.nav/500-1)*100,'Disponible €':a.cash,'Distributions cumulées €':a.accrued})
          card('Bilan de séance en euros',{'Variation nette':a.daily_net??null,'Coûts du jour':a.daily_cost??null,'Distributions du jour':a.distributions??null,'Valeur des positions':a.invested??null})
          const costs=a.cumulative_costs
          card('Coûts cumulés en euros',{'Frais':costs?.fee??null,'Glissement':costs?.slippage??null,'Change':costs?.fx_cost??null})
          card('Repli depuis le sommet',{'Écart %':Number.isFinite(a.drawdown)?100*a.drawdown:null})
          card('Positions · quantités',a.positions)
          card('Risque au stop € · hors frais et gaps',row.risk_eur || {})
          card('Stops en devise locale',row.stops)
          card('Classement',row.ranking)
          card('Signaux · critères et exclusions',row.notes)
          card('En attente · quantité / stop / motif',row.pending)
          card('Cours connus le',row.known)
          for(const o of row.orders)card((o.quantity>0?'Achat ':'Vente ')+o.symbol,o)
          add(out,'small','Mode '+(data.mode||'N/D')+' • Source SHA-256 '+data.source+' • Moteur '+data.engine)
        }catch{out.textContent='N/D · séance invalide'}
      }
      select.onchange()
    }catch{out.textContent='N/D · publication absente, invalide ou non vérifiée'}
    finally{button.disabled=false}
  }
  button.onclick=load
  root.querySelector('details').addEventListener('toggle',function(){if(this.open)load()})
}
