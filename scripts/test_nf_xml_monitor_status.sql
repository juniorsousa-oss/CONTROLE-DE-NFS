\set ON_ERROR_STOP on
begin;
do $$begin
 if not exists(select 1 from pg_roles where rolname='anon') then create role anon; end if;
 if not exists(select 1 from pg_roles where rolname='authenticated') then create role authenticated; end if;
 if not exists(select 1 from pg_roles where rolname='service_role') then create role service_role; end if;
end$$;
alter role service_role bypassrls;
create table public.nf_xml_documentos(importado_em timestamptz not null);
create table public.nf_xml_importacoes(criado_em timestamptz not null, resultado text not null);
grant select on public.nf_xml_documentos,public.nf_xml_importacoes to service_role;
insert into public.nf_xml_documentos values ('2026-12-01 12:00Z');
insert into public.nf_xml_importacoes values ('2026-12-02 12:00Z','DUPLICADO'), ('2099-01-01 12:00Z','INVALIDO');
\ir ../supabase/migrations/20261230_nf_xml_monitor_status.sql
set local role service_role;
do $$declare before_check timestamptz; after_check timestamptz; begin
 before_check:=public.nf_xml_monitor_status_get();
 if before_check is distinct from '2026-12-02 12:00Z'::timestamptz then raise exception 'fallback incorreto'; end if;
 after_check:=public.nf_xml_monitor_touch();
 if public.nf_xml_monitor_status_get() is distinct from greatest(before_check,after_check) then raise exception 'conferência incorreta'; end if;
 if (select count(*) from public.nf_xml_monitor_state)<>1 then raise exception 'singleton incorreto'; end if;
end$$;
reset role;
do $$begin
 if has_function_privilege('anon','public.nf_xml_monitor_touch()','EXECUTE')
 or has_function_privilege('authenticated','public.nf_xml_monitor_status_get()','EXECUTE')
 or has_table_privilege('anon','public.nf_xml_monitor_state','SELECT')
 then raise exception 'permissão pública indevida'; end if;
end$$;
select 'NFS_XML_MONITOR_STATUS_OK';
rollback;
