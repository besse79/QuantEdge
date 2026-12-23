"""Instrument-level Euronext product classification, independent of issuer status."""
from hashlib import sha256
from html.parser import HTMLParser
import json
import re
from .prospective import valid_isin
from .admission import clock
from .signed_review import unique


class Description(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values=[]

    def handle_starttag(self, tag, attrs):
        if tag=="meta" and dict(attrs).get("name")=="description":
            self.values.append(dict(attrs)["content"])


def classify(listing, receipt, raw, earliest, decision):
    isin, mic, symbol = (listing[k] for k in ("isin","mic","symbol"))
    key=isin+"-"+mic
    suffix={"XAMS":".AS","XPAR":".PA","XBRU":".BR","XLIS":".LS"}
    if (mic not in suffix or not valid_isin(isin) or listing["currency"]!="EUR"
            or any(listing[k]!=receipt[k] for k in ("symbol","isin","mic"))
            or receipt["execution_authorized"] is not False
            or receipt["url"]!="https://live.euronext.com/en/product/equities/"+key
            or sha256(raw).hexdigest()!=receipt["digest"]
            or not clock(earliest)<=clock(receipt["observed_at"])<=clock(decision)):
        raise ValueError("invalid source")
    text=raw.decode("utf8")
    page=Description()
    page.feed(text)
    desc,=page.values
    body,=re.findall(r'data-drupal-selector="drupal-settings-json"[^>]*>(.*?)</script>',text,re.S)
    meta=json.loads(body,object_pairs_hook=unique)["custom"]["instrument"]
    if (meta["isin"]!=isin or meta["mic"]!=mic or meta["product_data"]!=key
            or meta["symbol"]+suffix[mic]!=symbol or not meta["name"].strip()):
        raise ValueError("listing conflict")
    prefix="Stock "+" ".join(meta["name"].split())+" "
    marker=" "+isin+" "+mic+" "
    normalized=" ".join(desc.split())
    if not normalized.startswith("Stock ") or normalized.count(marker)!=1:
        raise ValueError("unrecognized description")
    label,tail=normalized.split(marker)
    known=("Common Stock","Rights / Subscriptions","Preferred Stock","Equity certificates",
           "Real estate certificates","Certificates","Others")
    product=next((k for k in known if label.endswith(" "+k)),None)
    if not product and label.startswith(prefix):
        product=label[len(prefix):]
    if not product or not tail.startswith("Euronext "):
        raise ValueError("unrecognized product")
    state={"Common Stock":"EQUITY_CANDIDATE","Rights / Subscriptions":"EXCLUDE_RIGHTS"}.get(product,"TYPE_REVIEW")
    if " ".join(listing["issuer"].split()).casefold()!=" ".join(meta["name"].split()).casefold():
        state="NAME_REVIEW" if state=="EQUITY_CANDIDATE" else state
    return dict(isin=isin,mic=mic,symbol=symbol,product=product,classification=state,
                display_name=label[6:-len(product)].strip(),
                observed_at=receipt["observed_at"],digest=receipt["digest"],
                identity_approved=False,execution_authorized=False)
