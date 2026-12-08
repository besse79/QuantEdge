export async function GET(){
 try{
  const response=await fetch((process.env.QUANTEDGE_API_URL||"http://127.0.0.1:8000")+"/scheduled-scan",{cache:"no-store",signal:AbortSignal.timeout(10000)});
  return new Response(await response.text(),{status:response.status,headers:{"Content-Type":"application/json"}});
 }catch{
  return Response.json({detail:"État du scan automatique indisponible"},{status:503});
 }
}
