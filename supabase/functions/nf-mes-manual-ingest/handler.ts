// Public inclusion-only XLSX entry. Gateway JWT verification remains enabled.
// The browser/Monitor cannot pass pre-parsed identities, a hash or timestamps.
import { parseMesWorkbook, readWorkbook } from "./workbook.ts";
const MIME="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
type Env={url?:string;serviceKey?:string;insert:(payload:Record<string,unknown>,url:string,key:string)=>Promise<unknown>};
const json=(content:unknown,status=200)=>new Response(JSON.stringify(content),{status,headers:{"content-type":"application/json","cache-control":"no-store"}});
const invalid=(reason:string,status=400)=>json({status:"COBERTURA_NAO_COMPROVADA",reasons:[reason]},status);
export async function handle(req:Request,env:Env):Promise<Response>{
 if(req.method!=="POST")return invalid("METODO_NAO_PERMITIDO",405);
 if(!env.url||!env.serviceKey)return invalid("SERVICO_NAO_CONFIGURADO",503);
 if(req.headers.get("content-type")?.split(";")[0]!==MIME)return invalid("ENVIE_XLSX_BRUTO",415);
 let p:Record<string,unknown>;
 try{p=await parseMesWorkbook(await readWorkbook(req));}catch{return invalid("MES_MANUAL_INVALIDO");}
  try {
    const data = await env.insert(p, env.url, env.serviceKey);
    if (!data || typeof data !== "object" || Array.isArray(data)) throw Error();
    // Strict output allowlist; no echo of fiscal identities or DB error details.
    const d = data as Record<string, unknown>;
    if (d.status === "COBERTURA_NAO_COMPROVADA") {
      const reasonAllow = new Set(["STATUS_PRE_NOTA_OU_NOTA_LANCADA_AUSENTE",
        "CARGA_INTEGRAL_OFICIAL_AUSENTE_OU_DEFASADA","CONTINUIDADE_HISTORICA_NAO_COMPROVADA",
        "EXTRACAO_MANUAL_SUPERADA","LIMITE_DE_CARGAS_MANUAIS"]);
      const reasons = Array.isArray(d.reasons) ? d.reasons.filter((x) => typeof x === "string" && reasonAllow.has(x)) : [];
      return json({ status: d.status, reasons: reasons.length ? reasons : ["COBERTURA_NAO_COMPROVADA"],
        continuity_missing: Number.isSafeInteger(d.continuity_missing) ? d.continuity_missing : 0 });
    }
    if ((d.status !== "RECEBIDA" && d.status !== "JA_RECEBIDA") ||
        !Number.isSafeInteger(d.overlay_id) || d.somente_supressao !== true ||
        d.continuity_ok !== true || !Number.isSafeInteger(d.total_origem)) throw Error();
    return json({ status: d.status, overlay_id: d.overlay_id, somente_supressao: true,
      continuity_ok: true, total_origem: d.total_origem, recebido_em: typeof d.recebido_em === "string" ? d.recebido_em : null });
  } catch {
    return invalid("MES_MANUAL_REJEITADO", 422);
  }
}
