export async function GET(request, {params}) {
  const {instrument} = await params;
  if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(instrument)) {
    return Response.json({detail:"Identifiant invalide"}, {status:422});
  }
  const api = process.env.QUANTEDGE_API_URL || "http://127.0.0.1:8000";
  try {
    const response = await fetch(api + "/v2/corporate-actions/" + instrument,
      {cache:"no-store", signal:AbortSignal.timeout(10000)});
    if (!response.ok) throw Error();
    const data = await response.json();
    if (data.execution_authorized !== false || data.instrument !== instrument ||
        data.coverage_certified !== false || data.cash_credit_permitted !== false ||
        data.adjustment_permitted !== false) throw Error();
    return Response.json(data, {headers:{"Cache-Control":"no-store"}});
  } catch {
    return Response.json({detail:"Historique indisponible"}, {status:503});
  }
}
