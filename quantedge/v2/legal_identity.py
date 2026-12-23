"""Public ISIN to legal entity cross-check for the isolated listings queue."""
import re
from .prospective import name, valid_isin
from .listing_probe import read
from .admission import clock


def check_lead(row, packet, earliest, decision):
    isin = row["isin"]
    if not valid_isin(isin) or row["identity_approved"] is not False or row["execution_authorized"] is not False:
        raise ValueError("invalid candidate")
    receipt, raw = packet
    url = "https://api.gleif.org/api/v1/lei-records?filter%5Bisin%5D=" + isin
    result = read(receipt, raw, url, isin, earliest, decision)
    published = clock(result["meta"]["goldenCopy"]["publishDate"])
    if published > clock(receipt["observed_at"]):
        raise ValueError("future publication")
    out = dict(isin=isin, digest=receipt["digest"], published_at=published.isoformat(),
               identity_approved=False, execution_authorized=False)
    if result["meta"]["pagination"]["total"] != 1 or len(result["data"]) != 1:
        return dict(out, status="NOT_UNIQUE")
    record, = result["data"]
    code = record["id"]
    if (not re.fullmatch("[A-Z0-9]{18}[0-9]{2}",code)
            or int("".join(str(int(x,36)) for x in code))%97 != 1
            or record["attributes"]["lei"] != code):
        raise ValueError("invalid legal entity identifier")
    reg = record["attributes"]["registration"]
    entity = record["attributes"]["entity"]
    if (reg["status"]!="ISSUED" or entity["status"]!="ACTIVE"
            or not clock(reg["initialRegistrationDate"]) <= clock(reg["lastUpdateDate"]) <= published
            or not clock(decision)<clock(reg["nextRenewalDate"])):
        return dict(out,status="ENTITY_REVIEW")
    legal = name(entity["legalName"]["name"])
    if not legal:
        raise ValueError("missing legal name")
    on_exchange = legal == name(row["issuer"])
    at_feed = legal == name(row["provider_name"])
    return dict(out,lei=code,legal_name=entity["legalName"]["name"],
                status=("BOTH_NAMES" if on_exchange and at_feed else "EXCHANGE_ONLY" if on_exchange
                        else "FEED_ONLY" if at_feed else "NAME_REVIEW"))
