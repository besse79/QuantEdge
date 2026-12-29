import PrivateScan from './PrivateScan'
import "./globals.css";
export const metadata = {title:"QuantEdge Research"};
export default function Layout({children}) {
 return <html lang="fr"><body className="qe-shell"><nav className="qe-nav"><a href="/scanner">01 · Scanner</a><a href="/paper">02 · Portefeuille</a><a href="/portfolio">03 · Backtest multi-actifs</a><a href="/research">04 · Recherche unitaire</a><a href="/admission">05 · Admission</a></nav><PrivateScan/>{children}</body></html>
}
