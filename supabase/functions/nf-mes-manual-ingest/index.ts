import { createClient } from "jsr:@supabase/supabase-js@2";
import { handle } from "./handler.ts";

Deno.serve((req) => handle(req, {
  secret: Deno.env.get("MONITOR_MES_INGEST_SECRET"),
  url: Deno.env.get("SUPABASE_URL"),
  serviceKey: Deno.env.get("SUPABASE_SERVICE_ROLE_KEY"),
  insert: async (payload, url, key) => {
    const client = createClient(url, key, { auth: { persistSession: false, autoRefreshToken: false } });
    const { data, error } = await client.rpc("nf_registrar_mes_manual_overlay", payload);
    if (error) throw new Error("RPC_REJEITADA");
    return data;
  },
}));
