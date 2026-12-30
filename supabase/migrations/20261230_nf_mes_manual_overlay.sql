-- Evidência manual MES: somente supressão, jamais cobertura integral.
-- Edge recebe XLSX bruto, extrai linhas, servidor verifica continuidade.
-- recebido_em é observado no servidor. Não há hora confiável de extração no XLSX.
create table public.nf_mes_manual_overlays (
  id bigint generated always as identity primary key,
  recebido_em timestamptz not null default now(),
  arquivo_sha256 text not null check (arquivo_sha256 ~ '^[0-9a-f]{64}$'),
  dados_sha256 text not null,
  baseline_carga_id bigint not null references public.nf_mes_lancadas_cargas(id),
  total_bruto integer not null check(total_bruto>0),
  total_lancadas integer not null check(total_lancadas>0),
  unique(arquivo_sha256),
  unique(dados_sha256)
);
create table public.nf_mes_manual_overlay_itens (
  overlay_id bigint not null references public.nf_mes_manual_overlays(id) on delete cascade,
  linha integer not null,
  numero_nf text not null, cnpj text, serie text,
  data_recebimento date,
  primary key(overlay_id,linha)
);
create index nf_mes_manual_overlay_identidade on public.nf_mes_manual_overlay_itens(numero_nf,cnpj,serie,overlay_id);
create index nf_mes_manual_overlay_data on public.nf_mes_manual_overlays(recebido_em desc);
create table public.nf_mes_manual_ingest_attempts(recebido_em timestamptz not null default now());
create index nf_mes_manual_ingest_attempts_data on public.nf_mes_manual_ingest_attempts(recebido_em);
alter table public.nf_mes_manual_ingest_attempts enable row level security;
revoke all on public.nf_mes_manual_ingest_attempts from public,anon,authenticated;
alter table public.nf_mes_manual_overlays enable row level security;
alter table public.nf_mes_manual_overlay_itens enable row level security;
revoke all on public.nf_mes_manual_overlays,public.nf_mes_manual_overlay_itens from public,anon,authenticated;
grant select,insert on public.nf_mes_manual_overlays,public.nf_mes_manual_overlay_itens to service_role;

create function public.nf_registrar_mes_manual_overlay(
 p_sha256 text,p_registros jsonb,p_total_origem integer
) returns jsonb language plpgsql security definer
set search_path to 'public','pg_temp' as $$
declare
 v_baseline record; v_overlay record; v_hash text; v_id bigint; v_lancadas integer; v_pre integer; v_missing integer;
begin
 if coalesce(p_sha256,'')!~'^[0-9a-f]{64}$'
   or p_total_origem is null or p_total_origem<2 or p_total_origem>100000
   or coalesce(jsonb_typeof(p_registros),'')<>'array'
 then raise exception 'MES_MANUAL_INVALIDO'; end if;
 if jsonb_array_length(p_registros)<>p_total_origem then raise exception 'MES_MANUAL_CONTAGEM_INVALIDA'; end if;
 if exists(select 1 from jsonb_array_elements(p_registros) r where jsonb_typeof(r)<>'object'
    or coalesce(r->>'status','') not in ('Nota lançada','Pré-nota lançada','Nota cancelada','Aguardando pré-nota','Aguardando suprimentos')
    or coalesce(r->>'data_recebimento','')!~'^\d{4}-\d{2}-\d{2}$'
    or (r->>'data_recebimento')::date>(now() at time zone 'America/Sao_Paulo')::date
    or (r->>'status' in ('Pré-nota lançada','Nota lançada') and public.nf_mes_numero_normalizado(r->>'numero_nf') is null))
 then raise exception 'MES_MANUAL_REGISTRO_INVALIDO'; end if;
 select count(*) filter(where r->>'status'='Nota lançada'),count(*) filter(where r->>'status'='Pré-nota lançada')
 into v_lancadas,v_pre from jsonb_array_elements(p_registros) r;
 if v_lancadas=0 or v_pre=0 then
   return jsonb_build_object('status','COBERTURA_NAO_COMPROVADA','reasons',jsonb_build_array('STATUS_PRE_NOTA_OU_NOTA_LANCADA_AUSENTE'));
 end if;
 perform pg_advisory_xact_lock(hashtext('nf_email_notificacoes'));
 if (select count(*) from public.nf_mes_manual_ingest_attempts where recebido_em>now()-interval '1 hour')>=40
    or (select count(*) from public.nf_mes_manual_ingest_attempts where recebido_em>now()-interval '24 hours')>=200
 then return jsonb_build_object('status','COBERTURA_NAO_COMPROVADA','reasons',jsonb_build_array('LIMITE_DE_CARGAS_MANUAIS'));end if;
 delete from public.nf_mes_manual_ingest_attempts where recebido_em<now()-interval '2 days';
 insert into public.nf_mes_manual_ingest_attempts default values;
 -- Only the actual, latest official extraction; never fall back from a
 -- partial/invalid official extraction to a preceding integral snapshot.
 -- Manual input may validate continuity against a recent historical official
 -- snapshot outside business hours. This never changes the independent
 -- 90-minute / same-day coverage requirements of the actual charging gate.
 select * into v_baseline from public.nf_mes_lancadas_cargas
 where empresa='01' and filial='0201' order by extraido_em desc,id desc limit 1;
 if not found or not v_baseline.cobertura_integral
   or v_baseline.extraido_em>now() or v_baseline.extraido_em<now()-interval '7 days'
   or (select count(*) from public.nf_mes_lancadas_itens where carga_id=coalesce(v_baseline.itens_carga_id,v_baseline.id))<>v_baseline.total_origem
 then return jsonb_build_object('status','COBERTURA_NAO_COMPROVADA','reasons',jsonb_build_array('CARGA_INTEGRAL_OFICIAL_AUSENTE_OU_DEFASADA')); end if;
 -- Ensure all previous launched identities (even missing CNPJ, repeated
 -- rows, status changes) exist in the raw file. Absence is never proof.
 select count(*) into v_missing from (
   select numero_nf,cnpj,serie,data_recebimento from public.nf_mes_lancadas_itens
   where carga_id=coalesce(v_baseline.itens_carga_id,v_baseline.id)
   except all
   select public.nf_mes_numero_normalizado(r->>'numero_nf'),public.nf_mes_cnpj_normalizado(r->>'cnpj'),
          public.nf_mes_numero_normalizado(r->>'serie'),(r->>'data_recebimento')::date
   from jsonb_array_elements(p_registros) r
 ) missing;
 if (select max((r->>'data_recebimento')::date) from jsonb_array_elements(p_registros) r)
    < (select max(data_recebimento) from public.nf_mes_lancadas_itens where carga_id=coalesce(v_baseline.itens_carga_id,v_baseline.id))
 then v_missing:=greatest(v_missing,1);end if;
 if v_missing>0 then
   return jsonb_build_object('status','COBERTURA_NAO_COMPROVADA','reasons',jsonb_build_array('CONTINUIDADE_HISTORICA_NAO_COMPROVADA'),'continuity_missing',v_missing);
 end if;
 select encode(sha256(convert_to(jsonb_agg(r order by r::text)::text,'UTF8')),'hex') into v_hash from jsonb_array_elements(p_registros) r;
 select * into v_overlay from public.nf_mes_manual_overlays where arquivo_sha256=p_sha256 or dados_sha256=v_hash order by id limit 1;
 if found then
   if v_overlay.dados_sha256<>v_hash then raise exception 'MES_MANUAL_HASH_CONFLITANTE';end if;
   if v_overlay.recebido_em<now()-interval '90 minutes' or v_overlay.recebido_em<v_baseline.extraido_em
      or exists(select 1 from public.nf_mes_manual_overlays where recebido_em>v_overlay.recebido_em)
   then return jsonb_build_object('status','COBERTURA_NAO_COMPROVADA','reasons',jsonb_build_array('EXTRACAO_MANUAL_SUPERADA'));end if;
   return jsonb_build_object('status','JA_RECEBIDA','overlay_id',v_overlay.id,'somente_supressao',true,'continuity_ok',true,'total_origem',v_overlay.total_lancadas,'recebido_em',v_overlay.recebido_em);
 end if;
 if (select count(*) from public.nf_mes_manual_overlays where recebido_em>now()-interval '1 hour')>=8
    or (select count(*) from public.nf_mes_manual_overlays where recebido_em>now()-interval '24 hours')>=64
 then return jsonb_build_object('status','COBERTURA_NAO_COMPROVADA','reasons',jsonb_build_array('LIMITE_DE_CARGAS_MANUAIS')); end if;
 insert into public.nf_mes_manual_overlays(arquivo_sha256,dados_sha256,baseline_carga_id,total_bruto,total_lancadas)
 values(p_sha256,v_hash,v_baseline.id,p_total_origem,v_lancadas) returning id into v_id;
 insert into public.nf_mes_manual_overlay_itens(overlay_id,linha,numero_nf,cnpj,serie,data_recebimento)
 select v_id,ord::integer,public.nf_mes_numero_normalizado(r->>'numero_nf'),public.nf_mes_cnpj_normalizado(r->>'cnpj'),
 public.nf_mes_numero_normalizado(r->>'serie'),(r->>'data_recebimento')::date
 from jsonb_array_elements(p_registros) with ordinality t(r,ord) where r->>'status'='Nota lançada';
 return jsonb_build_object('status','RECEBIDA','overlay_id',v_id,'somente_supressao',true,'continuity_ok',true,'total_origem',v_lancadas,'recebido_em',now());
end$$;
revoke all on function public.nf_registrar_mes_manual_overlay(text,jsonb,integer) from public,anon,authenticated;
grant execute on function public.nf_registrar_mes_manual_overlay(text,jsonb,integer) to service_role;

-- This helper cannot return ELEGIVEL. New official integral observations
-- supersede earlier manual overlays. Until then, any still-current positive
-- manual evidence only suppresses; it cannot establish fiscal completion.
create function public.nf_mes_manual_overlay_status(p_nf text,p_cnpj text,p_serie text,
 p_limite timestamptz,p_integral_em timestamptz,p_referencia timestamptz)
 returns text language sql stable set search_path to 'public','pg_temp' as $$
 with itens as (
  select i.* from public.nf_mes_manual_overlay_itens i
  join public.nf_mes_manual_overlays o on o.id=i.overlay_id
  where o.recebido_em>=greatest(p_integral_em,p_limite,p_referencia-interval '90 minutes')
    and o.recebido_em<=p_referencia
    and (o.recebido_em at time zone 'America/Sao_Paulo')::date=(p_referencia at time zone 'America/Sao_Paulo')::date
    and i.numero_nf=p_nf
 )
 select case
 when exists(select 1 from itens where cnpj is null) then 'IDENTIDADE_MES_INCOMPLETA'
 when exists(select 1 from itens where cnpj=p_cnpj and serie is null)
  and (select count(distinct coalesce(public.nf_mes_numero_normalizado(q.serie),'?'))
       from public.nf_processamentos q where public.nf_mes_numero_normalizado(q.numero_nf)=p_nf
         and public.nf_mes_cnpj_normalizado(q.cnpj_fornecedor)=p_cnpj)>1
 then 'SERIE_MES_AMBIGUA'
 when exists(select 1 from itens where cnpj=p_cnpj and (serie=p_serie or serie is null or p_serie is null))
 then 'NOTA_LANCADA_MES'
 else null end
$$;
revoke all on function public.nf_mes_manual_overlay_status(text,text,text,timestamptz,timestamptz,timestamptz) from public,anon,authenticated;

create or replace function public.nf_email_segunda_conferencia(p_referencia timestamptz default now())
 returns jsonb language plpgsql stable security definer
 set search_path to 'public','pg_temp' as $$
declare
  v_mes record;
  v_fresca boolean := false;
  v_status text;
  v_corte date;
  v_fiscal_limite date := (p_referencia at time zone 'America/Sao_Paulo')::date;
  v_fiscal_status text;
  v_fiscal_token text;
  v_elegiveis jsonb := '[]'::jsonb;
  v_resultados jsonb := '[]'::jsonb;
  v_quant integer := 0;
  v_total integer := 0;
begin
  select * into v_mes from public.nf_mes_lancadas_cargas
   where empresa='01' and filial='0201' order by extraido_em desc,id desc limit 1;
  if not found then
    v_status:='SEM_CARGA_MES';
  elsif not v_mes.cobertura_integral then
    v_status:='COBERTURA_MES_INCOMPLETA';
  elsif v_mes.extraido_em > p_referencia
    or p_referencia-v_mes.extraido_em > interval '90 minutes'
    or (v_mes.extraido_em at time zone 'America/Sao_Paulo')::date
       <> (p_referencia at time zone 'America/Sao_Paulo')::date
  then v_status:='CARGA_MES_DEFASADA';
  elsif (select count(*) from public.nf_mes_lancadas_itens i where i.carga_id=coalesce(v_mes.itens_carga_id,v_mes.id))
       <> v_mes.total_origem
  then v_status:='COBERTURA_MES_INCOMPLETA';
  else v_status:='OK'; v_fresca:=true; end if;

  -- O corte real vem da coluna A do STSUP01 completo, e só tem significado
  -- se foi calculado para a versão atualmente sincronizada da fonte fiscal.
  select s.version_token into v_fiscal_token
   from public.setta_consumer_sync_state s
   join public.data_sources d on d.source_key=s.source_key
     and d.last_update_at=s.source_updated_at
     and split_part(s.version_token,'|',1)='v'||d.version::text
     and d.status='ATUALIZADO'
   where s.consumer_key='controle_nfs' and s.source_key='nf' and s.status='ATUALIZADO';
  select case when c.stats->>'sts_digitacao_max' ~ '^\d{4}-\d{2}-\d{2}$'
          then (c.stats->>'sts_digitacao_max')::date else null end into v_corte
    from public.nf_mrp_carga_atual c
    where c.stats->>'sts_source_token'=v_fiscal_token limit 1;
  -- Exigir ao menos o último dia útil completo de digitação. Não exigir
  -- movimentos em sábados, domingos ou feriados, nem tratar recebimento do
  -- arquivo como prova de cobertura. Na ausência de movimento, não cobrar.
  v_fiscal_limite := v_fiscal_limite - 1;
  while not public.nf_eh_dia_util(v_fiscal_limite) loop
    v_fiscal_limite := v_fiscal_limite - 1;
  end loop;
  v_fiscal_status := case when v_corte is null then 'CORTE_NAO_AFERIDO'
      when v_corte<v_fiscal_limite then 'DEFASADO'
      when v_corte>(p_referencia at time zone 'America/Sao_Paulo')::date then 'CORTE_INVALIDO'
      else 'ATUALIZADO' end;

  with candidatas as (
    select p.id,public.nf_mes_numero_normalizado(p.numero_nf) nf,
      public.nf_mes_cnpj_normalizado(p.cnpj_fornecedor) cnpj,
      public.nf_mes_numero_normalizado(p.serie) serie,p.enviado_em,
      upper(trim(coalesce(p.empresa_sigla,''))) empresa_sigla
    from public.nf_processamentos p
    where p.enviado_em is not null
      and p.lancamento_verificado_em is not null
      and p.lancado_em is null
      and not coalesce(p.lancamento_conferencia_pendente,false)
      and public.nf_prazo_natureza_elegivel(p.tipo_documento,p.natureza)
      and p.lancamento_verificado_em > public.nf_prazo_vencimento_24h(p.enviado_em)
      and p_referencia > public.nf_prazo_vencimento_24h(p.enviado_em)
  ),
  classificadas as (
    select p.id,case
      when p.empresa_sigla <> 'SEN' then 'ESCOPO_MES_INDETERMINADO'
      when p.nf is null or p.cnpj is null then 'IDENTIDADE_NF_INCOMPLETA'
      when not v_fresca then 'AGUARDANDO_MES'
      when v_mes.extraido_em < public.nf_prazo_vencimento_24h(p.enviado_em)
        then 'MES_ANTERIOR_AO_PRAZO'
      when exists(select 1 from public.nf_mes_lancadas_itens i
        where i.carga_id=coalesce(v_mes.itens_carga_id,v_mes.id) and i.numero_nf=p.nf and i.cnpj is null)
        then 'IDENTIDADE_MES_INCOMPLETA'
      when exists(select 1 from public.nf_mes_lancadas_itens i
        where i.carga_id=coalesce(v_mes.itens_carga_id,v_mes.id) and i.numero_nf=p.nf and i.cnpj=p.cnpj
          and i.serie is null)
        and (select count(distinct coalesce(public.nf_mes_numero_normalizado(q.serie),'?'))
          from public.nf_processamentos q where public.nf_mes_numero_normalizado(q.numero_nf)=p.nf
            and public.nf_mes_cnpj_normalizado(q.cnpj_fornecedor)=p.cnpj) > 1
        then 'SERIE_MES_AMBIGUA'
      when exists(select 1 from public.nf_mes_lancadas_itens i
        where i.carga_id=coalesce(v_mes.itens_carga_id,v_mes.id) and i.numero_nf=p.nf and i.cnpj=p.cnpj
          and (i.serie=p.serie or i.serie is null or p.serie is null))
        then 'NOTA_LANCADA_MES'
      else coalesce(public.nf_mes_manual_overlay_status(
        p.nf,p.cnpj,p.serie,public.nf_prazo_vencimento_24h(p.enviado_em),v_mes.extraido_em,p_referencia),
        case when v_fiscal_status <> 'ATUALIZADO' then 'AGUARDANDO_STSUP01' else 'ELEGIVEL' end)
      end as status
    from candidatas p
  )
  select count(*),count(*) filter(where status='ELEGIVEL'),
    coalesce(jsonb_agg(to_jsonb(id::text) order by id) filter(where status='ELEGIVEL'),'[]'::jsonb),
    coalesce(jsonb_agg(jsonb_build_object('id',id::text,'status',status) order by id),'[]'::jsonb)
    into v_total,v_quant,v_elegiveis,v_resultados from classificadas;
  if v_status='OK' and v_fiscal_status<>'ATUALIZADO' then
    v_status := 'STSUP01_' || v_fiscal_status;
  end if;
  return jsonb_build_object('status',v_status,'carga_id',v_mes.id,
    'extraido_em',v_mes.extraido_em,'cobertura_integral',coalesce(v_mes.cobertura_integral,false),
    'total_origem',v_mes.total_origem,'corte_stsup01',v_corte,
    'corte_esperado_stsup01',v_fiscal_limite,'status_stsup01',v_fiscal_status,
    'quantidade_original',v_total,'quantidade_elegivel',v_quant,
    'quantidade_suprimida',v_total-v_quant,'elegiveis_ids',v_elegiveis,'resultados',v_resultados);
end;
$$;
revoke all on function public.nf_email_segunda_conferencia(timestamptz) from public,anon,authenticated;
grant execute on function public.nf_email_segunda_conferencia(timestamptz) to service_role;

