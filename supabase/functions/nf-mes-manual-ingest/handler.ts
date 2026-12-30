// Server-to-server upload ONLY. No CORS, no query, no baseline data returned.
const MAX_BYTES = 16 * 1024 * 1024;
const MAX_ROWS = 100000;
type Env = { secret?: string; url?: string; serviceKey?: string;
  insert: (payload: Record<string, unknown>, url: string, key: string) => Promise<unknown> };
const json = (content: unknown, status = 200) => new Response(JSON.stringify(content), {
  status, headers: { "content-type": "application/json", "cache-control": "no-store" },
});
const invalid = (reason: string, status = 400) => json({ status: "COBERTURA_NAO_COMPROVADA", reasons: [reason] }, status);

async function equalSecret(a: string, b: string) {
  const encode = new TextEncoder();
  const x = new Uint8Array(await crypto.subtle.digest("SHA-256", encode.encode(a)));
  const y = new Uint8Array(await crypto.subtle.digest("SHA-256", encode.encode(b)));
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}
async function parse(req: Request) {
  const len = Number(req.headers.get("content-length") || "0");
  if (!Number.isFinite(len) || len > MAX_BYTES || !req.body) throw Error("CORPO_INVALIDO");
  const reader = req.body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let received = 0, text = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    received += value.byteLength;
    if (received > MAX_BYTES) {
      await reader.cancel();
      throw Error("CORPO_INVALIDO");
    }
    text += decoder.decode(value, { stream: true });
  }
  text += decoder.decode();
  return JSON.parse(text);
}
const allowed = new Set(["Nota lançada","Pré-nota lançada","Nota cancelada","Aguardando pré-nota","Aguardando suprimentos"]);
const strOrNull = (v: unknown, regex: RegExp) => v === null || (typeof v === "string" && regex.test(v));
export async function handle(req: Request, env: Env): Promise<Response> {
  if (req.method !== "POST") return invalid("METODO_NAO_PERMITIDO", 405);
  if (!env.secret || env.secret.length < 32 || !env.url || !env.serviceKey)
    return invalid("SERVICO_NAO_CONFIGURADO", 503);
  const supplied = req.headers.get("x-monitor-mes-secret");
  if (!supplied || supplied.length > 256 || !await equalSecret(supplied, env.secret))
    return invalid("ACESSO_NEGADO", 403);
  if (!req.headers.get("content-type")?.startsWith("application/json"))
    return invalid("CORPO_INVALIDO", 415);
  let p: Record<string, unknown>;
  try {
    const v = await parse(req);
    if (!v || typeof v !== "object" || Array.isArray(v)) throw Error();
    const keys = Object.keys(v).sort().join("|");
    if (keys !== "p_extraido_em|p_registros|p_sha256|p_total_origem") throw Error();
    if (typeof v.p_extraido_em !== "string" || v.p_extraido_em.length > 40 ||
        !/(?:Z|[+-]\d{2}:\d{2})$/.test(v.p_extraido_em) ||
        !Number.isFinite(Date.parse(v.p_extraido_em))) throw Error();
    if (typeof v.p_sha256 !== "string" || !/^[0-9a-f]{64}$/.test(v.p_sha256)) throw Error();
    if (!Number.isInteger(v.p_total_origem) || v.p_total_origem < 2 || v.p_total_origem > MAX_ROWS ||
        !Array.isArray(v.p_registros) || v.p_registros.length !== v.p_total_origem) throw Error();
    for (const row of v.p_registros) {
      if (!row || typeof row !== "object" || Array.isArray(row) ||
          Object.keys(row).sort().join("|") !== "cnpj|data_recebimento|numero_nf|serie|status" ||
          !allowed.has(row.status) || !strOrNull(row.numero_nf,/^[1-9][0-9]{0,19}$/) ||
          !strOrNull(row.cnpj,/^[0-9]{14}$/) || !strOrNull(row.serie,/^[1-9][0-9]{0,9}$/) ||
          typeof row.data_recebimento !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(row.data_recebimento)) throw Error();
    }
    p = v;
  } catch {
    return invalid("MES_MANUAL_INVALIDO");
  }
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
      continuity_ok: true, total_origem: d.total_origem });
  } catch {
    return invalid("MES_MANUAL_REJEITADO", 422);
  }
}
