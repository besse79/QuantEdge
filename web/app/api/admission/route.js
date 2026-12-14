export const dynamic = "force-dynamic";
export async function GET(request) {
  const historical = new URL(request.url).searchParams.get("mode") === "historical";
  const api = process.env.QUANTEDGE_API_URL || "http://127.0.0.1:8000";
  async function read(path) {
    const response = await fetch(api + path, {cache:"no-store", signal:AbortSignal.timeout(10000)});
    if (!response.ok) throw Error();
    const data = await response.json();
    if (data.execution_authorized !== false) throw Error();
    return data;
  }
  try {
    const [review, events, benchmark] = await Promise.all([
      read("/v2/admission?details=true&historical=" + historical),
      read("/v2/corporate-actions").catch(() => null),
      read("/v2/benchmark").catch(() => null),
    ]);
    if (!Array.isArray(review.instruments) || review.instruments.length !== review.studied) throw Error();
    return Response.json({review, events, benchmark}, {headers:{"Cache-Control":"no-store"}});
  } catch {
    return Response.json({detail:"Contrôle indisponible"}, {status:503});
  }
}
