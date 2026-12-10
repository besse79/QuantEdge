export async function POST(request){
  try{
    const upstream=await fetch((process.env.QUANTEDGE_API_URL||"http://127.0.0.1:8000")+"/research-scan",{
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:await request.text(),
      cache:"no-store",
      signal:AbortSignal.timeout(600000)
    });
    return new Response(await upstream.text(),{
      status:upstream.status,
      headers:{"Content-Type":"application/json"}
    });
  }catch{
    return Response.json({detail:"Recherche MKD non certifiée indisponible"},{status:503});
  }
}
