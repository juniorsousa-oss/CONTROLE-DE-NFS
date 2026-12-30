-- Conferência XML: metadado único, sem acesso aos documentos ou alteração do acervo.
create table if not exists public.nf_xml_monitor_state (
 singleton boolean primary key default true check (singleton),
 checked_at timestamptz not null
);
alter table public.nf_xml_monitor_state enable row level security;
revoke all on table public.nf_xml_monitor_state from public, anon, authenticated;
grant select, insert, update on table public.nf_xml_monitor_state to service_role;

create or replace function public.nf_xml_monitor_touch()
returns timestamptz language sql security invoker set search_path = ''
as $$
 insert into public.nf_xml_monitor_state(singleton,checked_at)
 values(true,clock_timestamp())
 on conflict(singleton) do update
 set checked_at=greatest(public.nf_xml_monitor_state.checked_at,excluded.checked_at)
 returning checked_at;
$$;
revoke all on function public.nf_xml_monitor_touch() from public, anon, authenticated;
grant execute on function public.nf_xml_monitor_touch() to service_role;

create or replace function public.nf_xml_monitor_status_get()
returns timestamptz language sql stable security invoker set search_path = ''
as $$
 select greatest(
   (select checked_at from public.nf_xml_monitor_state where singleton),
   (select importado_em from public.nf_xml_documentos order by importado_em desc limit 1),
   (select criado_em from public.nf_xml_importacoes
    where resultado in ('INCLUIDO','DUPLICADO','CONFLITO')
    order by criado_em desc limit 1)
 );
$$;
revoke all on function public.nf_xml_monitor_status_get() from public, anon, authenticated;
grant execute on function public.nf_xml_monitor_status_get() to service_role;
