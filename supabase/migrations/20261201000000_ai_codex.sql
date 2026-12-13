-- 第三個 AI 評審：GPT Codex（老師 2026-12-13）：和Gemini、Claude 各評一次、各坐一席、一起平均。
-- 席位：老師 1～N、Gemini N＋1，之後依序是有開啟的Claude、GPT Codex。ai_codex 預設關閉，既有競賽行為不變；要先開啟 AI 評審。
alter table competitions add column if not exists ai_codex boolean not null default false;
alter table competitions drop constraint if exists competitions_ai_codex_check;
alter table competitions add constraint competitions_ai_codex_check check (ai_judge or not ai_codex);

-- 老師 5 人＋3 個 AI ＝ 8 席
alter table judge_slots drop constraint if exists judge_slots_slot_no_check;
alter table judge_slots add constraint judge_slots_slot_no_check check (slot_no between 1 and 8);
alter table scores drop constraint if exists scores_slot_no_check;
alter table scores add constraint scores_slot_no_check check (slot_no between 1 and 8);

alter table ai_runs drop constraint if exists ai_runs_source_check;
alter table ai_runs add constraint ai_runs_source_check check (source in ('external', 'claude', 'codex'));

/** 計入平均的總份數：老師人數＋（勾選計入時的 AI 數：0～3） */
create or replace function seat_count(c competitions) returns int
language sql immutable as $$
  select c.judge_count + case when c.ai_judge and c.ai_counted then 1 + c.ai_claude::int + c.ai_codex::int else 0 end
$$;

create or replace function lock_for_judging(p_competition uuid, p_actor uuid) returns jsonb
language plpgsql security definer set search_path = public as $$
declare c record; n int; locked int; excluded jsonb; ai uuid; a record; next_slot int;
begin
  select * into c from competitions where id = p_competition for update;
  if not found then raise exception '找不到競賽'; end if;
  if c.phase <> 'collecting' then raise exception '只有「檢核」階段可以開始評分'; end if;
  if c.judge_count = 0 and not c.ai_judge then raise exception '只有 AI 評分時，要開啟 AI 評審'; end if;

  select count(*) into n from judge_slots s join accounts acc on acc.id = s.account_id
    where s.competition_id = p_competition and s.slot_no <= c.judge_count and acc.active and acc.role = 'judge';
  if n < c.judge_count then raise exception '評審席位還沒排滿（% / %）', n, c.judge_count; end if;

  if (select coalesce(sum(max_score), 0) from rubric_items where rubric_id = c.rubric_id) <> 100 then
    raise exception '專題組評分表總分必須是 100';
  end if;
  if (select coalesce(sum(max_score), 0) from rubric_items where rubric_id = c.rubric_id_creative) <> 100 then
    raise exception '創意組評分表總分必須是 100';
  end if;

  delete from judging_locks where team_id in (select id from teams where competition_id = p_competition);
  insert into judging_locks (team_id, version_id, locked_by)
    select t.id, tc.version_id, p_actor from teams t join team_current tc on tc.team_id = t.id
    where t.competition_id = p_competition;   -- 不再有資格審查（老師決定：審查在系統外人工先做）；有設定正式版本的作品都進入評分
  get diagnostics locked = row_count;
  if locked = 0 then raise exception '沒有任何可以評分的作品（還沒有設定正式版本）'; end if;

  select coalesce(jsonb_agg(t.code order by t.code), '[]'::jsonb) into excluded from teams t
    where t.competition_id = p_competition and t.id not in (select team_id from judging_locks);

  delete from judge_slots where competition_id = p_competition and slot_no > c.judge_count;
  next_slot := c.judge_count;
  -- 依固定順序坐席位：Gemini（ai-）、Claude（ai2-）、GPT Codex（ai3-）
  for a in
    select * from (values (1, c.ai_judge, 'ai-', 'Gemini 評審'),
                          (2, c.ai_judge and c.ai_claude, 'ai2-', 'Claude 評審'),
                          (3, c.ai_judge and c.ai_codex, 'ai3-', 'GPT Codex 評審')) as v(ord, enabled, prefix, label)
    where v.enabled order by v.ord
  loop
    next_slot := next_slot + 1;
    select id into ai from accounts where competition_id = p_competition and role = 'ai' and login_id like a.prefix || '%' limit 1;
    if ai is null then
      insert into accounts (competition_id, login_id, display_name, role)
        values (p_competition, a.prefix || substr(replace(p_competition::text, '-', ''), 1, 8), a.label, 'ai')
        returning id into ai;
    end if;
    update accounts set active = true where id = ai;
    insert into judge_slots (competition_id, slot_no, account_id) values (p_competition, next_slot, ai);
  end loop;
  update rubrics set locked = true where id in (c.rubric_id, c.rubric_id_creative);
  update competitions set phase = 'judging' where id = p_competition;
  insert into admin_logs (competition_id, actor, action, target, detail)
    values (p_competition, p_actor, 'lock_for_judging', '',
            jsonb_build_object('locked', locked, 'excluded', excluded, 'judges', c.judge_count, 'ai', c.ai_judge, 'claude', c.ai_claude, 'codex', c.ai_codex));
  return jsonb_build_object('locked', locked, 'excluded', excluded);
end $$;

-- 既有的第一個 AI 帳號改用正式名稱（老師 2026-12-13）
update accounts set display_name = 'Gemini 評審' where role = 'ai' and login_id like 'ai-%';

revoke all on function seat_count(competitions) from public, anon, authenticated;
grant execute on function seat_count(competitions) to service_role;
revoke all on function lock_for_judging(uuid, uuid) from public, anon, authenticated;
grant execute on function lock_for_judging(uuid, uuid) to service_role;
