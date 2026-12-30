-- Segunda conferência MES (01 Energy / 0201 SEN).
-- Fotografia independente das pré-notas e da escrituração STSUP01.
-- Sem alterações retroativas nos registros fiscais nem no cronograma.
create table public.nf_mes_lancadas_cargas (
  id bigint generated always as identity primary key,
  extraido_em timestamptz not null,
  recebido_em timestamptz not null default now(),
  arquivo_sha256 text not null check (arquivo_sha256 ~ '^[0-9a-f]{64}$'),
  cobertura_integral boolean not null,
  total_origem integer not null check (total_origem > 0),
  registros_sha256 text not null,
  itens_carga_id bigint references public.nf_mes_lancadas_cargas(id),
  empresa text not null default '01' check (empresa = '01'),
  filial text not null default '0201' check (filial = '0201'),
  unique (extraido_em, arquivo_sha256)
);
create table public.nf_mes_lancadas_itens (
  carga_id bigint not null references public.nf_mes_lancadas_cargas(id),
  linha integer not null,
  numero_nf text,
  cnpj text,
  serie text,
  data_recebimento date,
  primary key (carga_id, linha)
);
create index nf_mes_lancadas_itens_identidade
  on public.nf_mes_lancadas_itens(carga_id, numero_nf, cnpj, serie);
create index nf_mes_lancadas_cargas_conteudo
  on public.nf_mes_lancadas_cargas(registros_sha256,total_origem) where itens_carga_id is null;
create index nf_mes_lancadas_cargas_extraido
  on public.nf_mes_lancadas_cargas(extraido_em desc,id desc);
alter table public.nf_mes_lancadas_cargas enable row level security;
alter table public.nf_mes_lancadas_itens enable row level security;
revoke all on public.nf_mes_lancadas_cargas,public.nf_mes_lancadas_itens from public,anon,authenticated;
grant select,insert on public.nf_mes_lancadas_cargas,public.nf_mes_lancadas_itens to service_role;
grant usage,select on sequence public.nf_mes_lancadas_cargas_id_seq to service_role;

create function public.nf_mes_numero_normalizado(p_valor text)
 returns text language sql immutable set search_path to 'pg_catalog' as $$
 select case when trim(coalesce(p_valor,'')) ~ '^[0-9]+$'
    then nullif(ltrim(trim(p_valor),'0'),'') else null end
$$;
create function public.nf_mes_cnpj_normalizado(p_valor text)
 returns text language sql immutable set search_path to 'pg_catalog' as $$
 select case when trim(coalesce(p_valor,'')) ~ '^[0-9./ -]+$'
   and length(regexp_replace(p_valor,'[^0-9]','','g'))=14
   and regexp_replace(p_valor,'[^0-9]','','g') <> '00000000000000'
   then regexp_replace(p_valor,'[^0-9]','','g') else null end
$$;

-- Chamada administrativa: grava cabeçalho + todos os itens na mesma transação.
-- Mesmo conteúdo extraído novamente é uma observação nova; retransmitir o
-- mesmo arquivo/instante é idempotente. Nenhum registro Protheus é alterado.
create function public.nf_registrar_mes_lancadas(
  p_extraido_em timestamptz, p_sha256 text, p_cobertura_integral boolean,
  p_registros jsonb, p_total_origem integer
) returns jsonb language plpgsql security definer
set search_path to 'public','pg_temp' as $$
declare
  v_id bigint;
  v_invalidos integer;
  v_sem_numero integer;
  v_cobertura boolean;
  v_itens_carga bigint;
  v_registros_sha256 text;
begin
  if p_extraido_em is null or p_extraido_em > now() + interval '2 minutes'
      or p_extraido_em < now()-interval '7 days'
      or coalesce(p_sha256,'') !~ '^[0-9a-f]{64}$'
      or p_cobertura_integral is null or p_total_origem is null
      or p_total_origem <= 0 or p_total_origem > 100000
      or coalesce(jsonb_typeof(p_registros),'') <> 'array'
  then raise exception 'CARGA_MES_INVALIDA'; end if;
  if jsonb_array_length(p_registros) <> p_total_origem
  then raise exception 'CARGA_MES_INCOMPLETA'; end if;
  if exists (select 1 from jsonb_array_elements(p_registros) r
    where jsonb_typeof(r) <> 'object'
      or trim(coalesce(r->>'status','')) <> 'Nota lançada')
  then raise exception 'STATUS_MES_INVALIDO'; end if;
  perform pg_advisory_xact_lock(hashtext('nf_email_notificacoes'));
  select id,cobertura_integral into v_id,v_cobertura
  from public.nf_mes_lancadas_cargas
  where extraido_em=p_extraido_em and arquivo_sha256=p_sha256;
  if found then
    return jsonb_build_object('status','JA_RECEBIDA','carga_id',v_id,'cobertura_integral',v_cobertura);
  end if;
  -- Identidade incompleta sem número pode pertencer a qualquer NF. Neste
  -- caso a ausência não é conclusiva para nenhuma candidata; não cobrar.
  select count(*) filter (where public.nf_mes_numero_normalizado(r->>'numero_nf') is null),
         count(*) filter (where public.nf_mes_numero_normalizado(r->>'numero_nf') is null
                          or public.nf_mes_cnpj_normalizado(r->>'cnpj') is null)
    into v_sem_numero,v_invalidos from jsonb_array_elements(p_registros) r;
  v_cobertura := p_cobertura_integral and v_sem_numero=0;
  -- Extrações frequentes do mesmo conteúdo normalizado preservam todas as observações
  -- sem multiplicar milhares de linhas idênticas no banco. Comparamos
  -- SHA-256 do conteúdo normalizado, inclusive quando o Excel gera um
  -- arquivo com metadados diferentes. O hash do arquivo sempre é preservado.
  v_registros_sha256 := encode(sha256(convert_to(p_registros::text,'UTF8')),'hex');
  select id into v_itens_carga from public.nf_mes_lancadas_cargas
    where registros_sha256=v_registros_sha256
      and total_origem=p_total_origem and itens_carga_id is null
    order by id limit 1;
  insert into public.nf_mes_lancadas_cargas
   (extraido_em,arquivo_sha256,cobertura_integral,total_origem,registros_sha256,itens_carga_id)
   values(p_extraido_em,p_sha256,v_cobertura,p_total_origem,v_registros_sha256,v_itens_carga)
   returning id into v_id;
  if v_itens_carga is null then
  insert into public.nf_mes_lancadas_itens
    (carga_id,linha,numero_nf,cnpj,serie,data_recebimento)
  select v_id, ord::integer,
    public.nf_mes_numero_normalizado(r->>'numero_nf'),
    public.nf_mes_cnpj_normalizado(r->>'cnpj'),
    public.nf_mes_numero_normalizado(r->>'serie'),
    nullif(r->>'data_recebimento','')::date
  from jsonb_array_elements(p_registros) with ordinality t(r,ord);
  end if;
  return jsonb_build_object('status','RECEBIDA','carga_id',v_id,
    'total_origem',p_total_origem,'identidades_incompletas',v_invalidos,
    'cobertura_integral',v_cobertura);
end;
$$;
revoke all on function public.nf_registrar_mes_lancadas(timestamptz,text,boolean,jsonb,integer) from public,anon,authenticated;
grant execute on function public.nf_registrar_mes_lancadas(timestamptz,text,boolean,jsonb,integer) to service_role;

-- Cada envio registra a versão fiscal original E a fotografia MES utilizada.
-- Os logs e cabeçalhos antigos ficam intactos.
alter table public.nf_email_notificacoes
 add column if not exists mes_carga_id bigint references public.nf_mes_lancadas_cargas(id),
 add column if not exists mes_extraido_em timestamptz,
 add column if not exists mes_suprimidas integer,
 add column if not exists corte_stsup01 date;

-- Consulta determinística. Apenas para candidatas vencidas no critério já
-- vigente: enviado, verificação fiscal posterior ao prazo, sem TES confirmado
-- ou revisão de fornecedor. Não transforma MES em confirmação Protheus.
create function public.nf_email_segunda_conferencia(p_referencia timestamptz default now())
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
      when v_fiscal_status <> 'ATUALIZADO' then 'AGUARDANDO_STSUP01'
      else 'ELEGIVEL' end as status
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

-- Prévia autenticada pela mesma interface já utilizada para consultar NFs.
-- Retorna somente IDs e situação (não expõe o acervo bruto do MES).
create function public.nf_email_previa_segunda_conferencia()
 returns jsonb language sql stable security definer
 set search_path to 'public','pg_temp' as $$
 select public.nf_email_segunda_conferencia(now())
$$;
revoke all on function public.nf_email_previa_segunda_conferencia() from public;
grant execute on function public.nf_email_previa_segunda_conferencia() to anon,authenticated,service_role;

-- Preserva os controles, cronograma, destinatários, baseline e deduplicação atuais.
CREATE OR REPLACE FUNCTION public.nf_email_claim(p_modo text, p_destinatarios text, p_cc text DEFAULT ''::text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
declare
  v_sync record;
  v_config record;
  v_dia date := (now() at time zone 'America/Sao_Paulo')::date;
  v_quant integer;
  v_items jsonb;
  v_ids jsonb;
  v_id uuid;
  v_limit integer;
  v_mes jsonb;
begin
  if p_modo = 'PRODUCAO' and not public.nf_eh_dia_util(v_dia) then
    return jsonb_build_object('status','FERIADO_OU_FIM_DE_SEMANA');
  end if;
  if p_modo not in ('TESTE','PRODUCAO') then
    raise exception 'MODO_INVALIDO';
  end if;
  if length(trim(coalesce(p_destinatarios,''))) < 6 then
    raise exception 'DESTINATARIO_NAO_CONFIGURADO';
  end if;
  perform pg_advisory_xact_lock(hashtext('nf_email_notificacoes'));
  select version_token, status, synced_at
    into v_sync from public.setta_consumer_sync_state
    where consumer_key='controle_nfs' and source_key='nf';
  if not found or v_sync.status <> 'ATUALIZADO' then
    return jsonb_build_object('status','SEM_STSUP01_VALIDO');
  end if;
  select * into v_config from public.nf_email_controle where singleton=true;
  if p_modo = 'PRODUCAO' then
    if not coalesce(v_config.producao_ativa,false) then
      return jsonb_build_object('status','PRODUCAO_DESATIVADA');
    end if;
    -- Produção somente após uma nova carga válida, posterior à ativação.
    if v_config.producao_inicio is null
       or v_sync.synced_at is null
       or v_sync.synced_at <= v_config.producao_inicio
       or now() - v_sync.synced_at > interval '24 hours'
    then
      return jsonb_build_object('status','AGUARDANDO_STSUP01_ATUALIZADO');
    end if;
    if v_sync.version_token = v_config.versao_baseline then
      return jsonb_build_object('status','AGUARDANDO_NOVA_VERSAO');
    end if;
    if exists(
      select 1 from public.nf_email_notificacoes
      where modo='PRODUCAO' and source_version=v_sync.version_token
    ) then
      return jsonb_build_object('status','VERSAO_JA_PROCESSADA');
    end if;
  end if;
  v_limit := case when p_modo='TESTE' then 4 else 2 end;
  if (select count(*) from public.nf_email_notificacoes
      where modo=p_modo and data_local=v_dia) >= v_limit then
    return jsonb_build_object('status','LIMITE_DIARIO');
  end if;
  v_mes := public.nf_email_segunda_conferencia(now());
  if v_mes->>'status' <> 'OK' then
    return jsonb_build_object('status','AGUARDANDO_CONFERENCIA_FONTES','motivo',v_mes->>'status');
  end if;
  with elegiveis as (
    select p.id,p.numero_nf,p.fornecedor_padrao,p.natureza,p.enviado_em,
      coalesce(nullif(p.arquivo_final,''),p.arquivo_original) as arquivo,
      public.nf_dias_atraso_uteis(public.nf_prazo_vencimento_24h(p.enviado_em),now()) as dias_atraso
    from public.nf_processamentos p
    where p.enviado_em is not null
      and p.lancamento_verificado_em is not null
      and p.lancado_em is null
      and not coalesce(p.lancamento_conferencia_pendente,false)
      and public.nf_prazo_natureza_elegivel(p.tipo_documento,p.natureza)
      and p.lancamento_verificado_em > public.nf_prazo_vencimento_24h(p.enviado_em)
      and now() > public.nf_prazo_vencimento_24h(p.enviado_em)
      and p.id::text in (select jsonb_array_elements_text(v_mes->'elegiveis_ids'))
  )
  select count(*),
   coalesce(jsonb_agg(jsonb_build_object(
     'id', id::text,
     'nf', coalesce(numero_nf,''),
     'fornecedor',coalesce(fornecedor_padrao,''),
     'natureza', coalesce(natureza,''),
     'enviado_em',to_char(enviado_em at time zone 'America/Sao_Paulo','DD/MM/YYYY HH24:MI'),
     'arquivo',coalesce(arquivo,''),
     'dias_atraso', coalesce(dias_atraso,0)
   ) order by numero_nf,fornecedor_padrao), '[]'::jsonb),
   coalesce(jsonb_agg(to_jsonb(id::text) order by id), '[]'::jsonb)
  into v_quant,v_items,v_ids from elegiveis;
  if v_quant=0 then
    return jsonb_build_object('status',
      case when (v_mes->>'quantidade_suprimida')::integer>0
           then 'SEM_PENDENCIAS_APOS_MES' else 'SEM_PENDENCIAS' end);
  end if;
  if v_quant>500 then
    return jsonb_build_object('status','EXCESSO_REGISTROS','quantidade',v_quant);
  end if;
  insert into public.nf_email_notificacoes
    (modo,source_version,data_local,status,destinatarios,cc,qtd_nfs,nf_ids,
     mes_carga_id,mes_extraido_em,mes_suprimidas,corte_stsup01)
  values
    (p_modo,v_sync.version_token,v_dia,'EM_PROCESSAMENTO',
     p_destinatarios,coalesce(p_cc,''),v_quant,v_ids,
     (v_mes->>'carga_id')::bigint,(v_mes->>'extraido_em')::timestamptz,
     (v_mes->>'quantidade_suprimida')::integer,(v_mes->>'corte_stsup01')::date)
  returning id into v_id;
  return jsonb_build_object(
    'status','PRONTO','id',v_id,'source_version',v_sync.version_token,
    'quantidade',v_quant,'items',v_items,'data_local',v_dia
  );
end;
$function$;

CREATE OR REPLACE FUNCTION public.nf_email_piloto_claim(p_destinatarios text, p_cc text DEFAULT ''::text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
declare
  v_sync record;
  v_config record;
  v_date date := (now() at time zone 'America/Sao_Paulo')::date;
  v_time time := (now() at time zone 'America/Sao_Paulo')::time;
  v_dow integer := extract(isodow from now() at time zone 'America/Sao_Paulo');
  v_count integer;
  v_last_sent timestamptz;
  v_fresh boolean := false;
  v_version text;
  v_reason text;
  v_quant integer := 0;
  v_items jsonb := '[]'::jsonb;
  v_ids jsonb := '[]'::jsonb;
  v_id uuid;
  v_mes jsonb;
begin
  if not public.nf_eh_dia_util(v_date) then
    return jsonb_build_object('status','FERIADO_OU_FIM_DE_SEMANA');
  end if;
  if length(trim(coalesce(p_destinatarios,''))) < 6 then
    return jsonb_build_object('status','DESTINATARIOS_NAO_CONFIGURADOS');
  end if;
  perform pg_advisory_xact_lock(hashtext('nf_email_notificacoes'));
  select * into v_config from public.nf_email_controle where singleton=true;
  if not found or not v_config.piloto_ativo or v_config.producao_ativa
    or v_config.piloto_inicio is null or v_config.piloto_ate is null
    or now()<v_config.piloto_inicio or now()>=v_config.piloto_ate
  then return jsonb_build_object('status','PILOTO_INATIVO'); end if;
  if v_dow>5 or v_time < time '08:00' or v_time > time '18:00'
  then return jsonb_build_object('status','FORA_JANELA'); end if;
  select count(*), max(iniciado_em) into v_count,v_last_sent
  from public.nf_email_notificacoes
  where modo='PILOTO' and data_local=v_date;
  if v_count>=2 then return jsonb_build_object('status','LIMITE_DIARIO'); end if;
  select version_token,status,synced_at into v_sync
  from public.setta_consumer_sync_state
  where consumer_key='controle_nfs' and source_key='nf';
  v_fresh := coalesce(v_sync.status='ATUALIZADO'
     and v_sync.synced_at >= v_config.piloto_inicio
     and v_sync.synced_at <= now()
     and now()-v_sync.synced_at <= interval '24 hours'
     and v_sync.version_token is not null
     and v_sync.version_token <> v_config.piloto_baseline,false);
  if v_fresh and exists(
    select 1 from public.nf_email_notificacoes
    where modo='PILOTO' and source_version=v_sync.version_token
  ) then v_fresh:=false; end if;

  if v_count>0 then
    -- Segundo aviso: só se o STSUP01 recebeu uma versão inédita
    -- DEPOIS do primeiro envio do dia.
    if not v_fresh or v_sync.synced_at <= v_last_sent then
      return jsonb_build_object('status','AGUARDANDO_NOVA_VERSAO');
    end if;
  end if;

  if v_fresh then
    v_mes := public.nf_email_segunda_conferencia(now());
    if v_mes->>'status' <> 'OK' then
      return jsonb_build_object('status','AGUARDANDO_CONFERENCIA_FONTES','motivo',v_mes->>'status');
    end if;
    with elegiveis as (
      select p.id,p.numero_nf,p.fornecedor_padrao,p.natureza,p.enviado_em,
        coalesce(nullif(p.arquivo_final,''),p.arquivo_original) as arquivo,
        public.nf_dias_atraso_uteis(
          public.nf_prazo_vencimento_24h(p.enviado_em),now()
        ) as dias_atraso
      from public.nf_processamentos p
      where p.enviado_em is not null
        and p.lancamento_verificado_em is not null
        and p.lancado_em is null
        and not coalesce(p.lancamento_conferencia_pendente,false)
        and public.nf_prazo_natureza_elegivel(p.tipo_documento,p.natureza)
        and p.lancamento_verificado_em > public.nf_prazo_vencimento_24h(p.enviado_em)
        and now() > public.nf_prazo_vencimento_24h(p.enviado_em)
        and p.id::text in (select jsonb_array_elements_text(v_mes->'elegiveis_ids'))
    )
    select count(*),
      coalesce(jsonb_agg(jsonb_build_object(
        'id',id::text,
        'nf',coalesce(numero_nf,''),
        'fornecedor',coalesce(fornecedor_padrao,''),
        'natureza',coalesce(natureza,''),
        'enviado_em',to_char(enviado_em at time zone 'America/Sao_Paulo','DD/MM/YYYY HH24:MI'),
        'dias_atraso',coalesce(dias_atraso,0),
        'arquivo',coalesce(arquivo,'')
      ) order by numero_nf,fornecedor_padrao),'[]'::jsonb),
      coalesce(jsonb_agg(to_jsonb(id::text) order by id),'[]'::jsonb)
    into v_quant,v_items,v_ids from elegiveis;
    if v_quant>500 then return jsonb_build_object('status','EXCESSO_REGISTROS'); end if;
    v_version:=v_sync.version_token;
    v_reason:=case when v_quant=0 then 'SEM_PENDENCIAS'
      else 'COM_PENDENCIAS' end;
  else
    -- Sem fonte atualizada: não declarar que inexistem NFs.
    -- A mensagem sinalizará que o STSUP01 ainda precisa ser atualizado.
    v_version:='PILOTO-STATUS-'||to_char(v_date,'YYYY-MM-DD');
    v_reason:='AGUARDANDO_STSUP01';
  end if;

  insert into public.nf_email_notificacoes
    (modo,source_version,data_local,status,destinatarios,cc,qtd_nfs,nf_ids,
     mes_carga_id,mes_extraido_em,mes_suprimidas,corte_stsup01)
  values
    ('PILOTO',v_version,v_date,'EM_PROCESSAMENTO',
     p_destinatarios,coalesce(p_cc,''),v_quant,v_ids,
     (v_mes->>'carga_id')::bigint,(v_mes->>'extraido_em')::timestamptz,
     (v_mes->>'quantidade_suprimida')::integer,(v_mes->>'corte_stsup01')::date)
  returning id into v_id;

  return jsonb_build_object(
    'status','PRONTO','id',v_id,'source_version',v_version,
    'quantidade',v_quant,'items',v_items,'data_local',v_date,
    'tipo_piloto',v_reason
  );
end;
$function$;

CREATE OR REPLACE FUNCTION public.nf_email_pulse()
 RETURNS bigint
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
declare
  v_token text;
  v_request bigint;
  v_local timestamp := now() at time zone 'America/Sao_Paulo';
  v_sync record;
  v_cfg record;
  v_mes jsonb;
begin
  if not public.nf_eh_dia_util(v_local::date) then return null; end if;
  if extract(isodow from v_local)>5 or v_local::time<time '07:00'
     or v_local::time>time '18:00'
  then return null; end if;

  select * into v_cfg from public.nf_email_controle where singleton=true;
  if not found or not v_cfg.producao_ativa or v_cfg.producao_inicio is null
  then return null; end if;

  select version_token,status,synced_at into v_sync
  from public.setta_consumer_sync_state
  where consumer_key='controle_nfs' and source_key='nf';

  if not found or v_sync.status <> 'ATUALIZADO'
     or v_sync.synced_at is null
     or v_sync.synced_at <= v_cfg.producao_inicio
     or now()-v_sync.synced_at > interval '24 hours'
     or v_sync.version_token=v_cfg.versao_baseline
  then return null; end if;

  if exists(
    select 1 from public.nf_email_notificacoes
    where modo='PRODUCAO' and source_version=v_sync.version_token
  ) then return null; end if;

  if (select count(*) from public.nf_email_notificacoes
      where modo='PRODUCAO'
      and data_local=v_local::date) >= 2
  then return null; end if;

  -- Não chamar a API se a segunda conferência não for atual e conclusiva.
  -- A RPC de claim repete a mesma verificação sob lock antes de gravar o lote.
  v_mes := public.nf_email_segunda_conferencia(now());
  if v_mes->>'status' <> 'OK'
     or coalesce((v_mes->>'quantidade_elegivel')::integer,0)=0
  then return null; end if;
  -- Não chamar o Power Automate com lista vazia.
  if not exists(
    select 1 from public.nf_processamentos p
    where p.enviado_em is not null
      and p.lancamento_verificado_em is not null
      and p.lancado_em is null
      and not coalesce(p.lancamento_conferencia_pendente,false)
      and public.nf_prazo_natureza_elegivel(p.tipo_documento,p.natureza)
      and p.lancamento_verificado_em > public.nf_prazo_vencimento_24h(p.enviado_em)
      and now() > public.nf_prazo_vencimento_24h(p.enviado_em)
      and p.id::text in (select jsonb_array_elements_text(v_mes->'elegiveis_ids'))
  ) then return null; end if;

  select decrypted_secret into v_token
  from vault.decrypted_secrets
  where name='NFS_EMAIL_API_TOKEN' limit 1;

  if v_token is null or length(v_token)<32 then return null; end if;

  select net.http_post(
    url => 'https://cuixazpxkvniqldmmnth.supabase.co/functions/v1/nf-email-api',
    body => '{"mode":"PRODUCAO"}'::jsonb,
    headers => jsonb_build_object(
      'Content-Type','application/json',
      'x-nfs-notification-token',v_token
    ),
    timeout_milliseconds => 20000
  ) into v_request;
  return v_request;
end;
$function$;

