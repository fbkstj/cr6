-- 三個 AI 評審各自決定分數要不要計入平均（老師 2026-12-13）。
-- ai_counted＝Gemini、claude_counted＝Claude、codex_counted＝GPT Codex；不計入的分數照樣保存，只當參考。
alter table competitions add column if not exists claude_counted boolean not null default true;
alter table competitions add column if not exists codex_counted boolean not null default true;
-- true＝勾選的 AI 先平均、合起來算一位評審（只影響平均的算法，收齊的份數不變）
alter table competitions add column if not exists ai_combined boolean not null default false;

-- 只有 AI 評分（老師 0 人）：至少要有一個 AI 的分數計入
alter table competitions drop constraint if exists competitions_ai_only_check;
alter table competitions add constraint competitions_ai_only_check check (
  judge_count > 0 or (ai_judge and (ai_counted or (ai_claude and claude_counted) or (ai_codex and codex_counted))));

/** 計入平均的席位編號：老師 1～N，加上有勾選計入的 AI 的席位（中間的 AI 不計入時編號不連續） */
create or replace function counted_slots(c competitions) returns int[]
language sql immutable as $$
  select coalesce(array_agg(s.n order by s.n), '{}') from (
    select generate_series(1, c.judge_count) as n
    union all
    select c.judge_count + a.pos::int from (
      select row_number() over (order by v.ord) as pos, v.counted
      from (values (1, true, c.ai_counted), (2, c.ai_claude, c.claude_counted), (3, c.ai_codex, c.codex_counted)) as v(ord, enabled, counted)
      where c.ai_judge and v.enabled
    ) a where a.counted
  ) s
$$;

create or replace function seat_count(c competitions) returns int
language sql immutable as $$ select cardinality(counted_slots(c)) $$;

create or replace function publish_results(p_competition uuid, p_actor uuid, p_snapshot jsonb) returns uuid
language plpgsql security definer set search_path = public as $$
declare c competitions; slots int[]; missing int; pid uuid;
begin
  select * into c from competitions where id = p_competition for update;
  if not found then raise exception '找不到競賽'; end if;
  if c.phase <> 'settling' then raise exception '只有「結算」階段可以公布'; end if;
  if jsonb_typeof(p_snapshot -> 'teams') <> 'array' then raise exception '結果快照格式錯誤'; end if;
  slots := counted_slots(c);
  select count(*) into missing from judging_locks jl join teams t on t.id = jl.team_id
    where t.competition_id = p_competition
      and (select count(*) from scores s where s.team_id = jl.team_id and s.status = 'submitted' and s.slot_no = any(slots)) < cardinality(slots);
  if missing > 0 then raise exception '還有 % 件作品的評分沒有收齊', missing; end if;
  if exists (select 1 from publications where competition_id = p_competition and revoked_at is null) then
    raise exception '已經公布過了，請先撤回';
  end if;
  insert into publications (competition_id, published_by, snapshot) values (p_competition, p_actor, p_snapshot) returning id into pid;
  update competitions set phase = 'published' where id = p_competition;
  insert into admin_logs (competition_id, actor, action, target, detail)
    values (p_competition, p_actor, 'publish', pid::text, jsonb_build_object('teams', jsonb_array_length(p_snapshot -> 'teams')));
  return pid;
end $$;

revoke all on function counted_slots(competitions) from public, anon, authenticated;
grant execute on function counted_slots(competitions) to service_role;
revoke all on function seat_count(competitions) from public, anon, authenticated;
grant execute on function seat_count(competitions) to service_role;
revoke all on function publish_results(uuid, uuid, jsonb) from public, anon, authenticated;
grant execute on function publish_results(uuid, uuid, jsonb) to service_role;
