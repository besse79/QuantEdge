export async function GET(){
  try{
    const upstream=await fetch((process.env.QUANTEDGE_API_URL||"http://127.0.0.1:8000")+"/scan-markets",{
      cache:"no-store",
      signal:AbortSignal.timeout(20000)
    });
    return new Response(await upstream.text(),{
      status:upstream.status,
      headers:{"Content-Type":"application/json"}
    });
  }catch{
    return Response.json({detail:"Univers actif MarketDataHub indisponible"},{status:503});
  }
}
