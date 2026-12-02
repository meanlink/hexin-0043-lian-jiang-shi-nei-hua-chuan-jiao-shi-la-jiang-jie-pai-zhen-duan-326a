-- 050：封段波形更正、重新诊断与补练卡签收/撤卡生命周期
ALTER TABLE rowing_segments
    ADD COLUMN IF NOT EXISTS waveform_revision integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS recompute_job_id bigint REFERENCES jobs(id);

-- 更正后进入重算态：此期间签收接口一律拒绝
ALTER TABLE rowing_segments DROP CONSTRAINT IF EXISTS rowing_segments_state_check;
ALTER TABLE rowing_segments
    ADD CONSTRAINT rowing_segments_state_check
    CHECK (state IN ('open','decoding','diagnosed','unsupported','assigned','accepted','correcting'));

-- 每次读数更正留痕：同一刻的并发更正按事务串行落库，全部纳入最新波形
CREATE TABLE IF NOT EXISTS waveform_corrections (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    segment_id bigint NOT NULL REFERENCES rowing_segments,
    tick integer NOT NULL CHECK (tick BETWEEN 0 AND 79),
    old_load_value integer CHECK (old_load_value BETWEEN 0 AND 120),
    old_slide_value integer CHECK (old_slide_value BETWEEN 0 AND 100),
    new_load_value integer NOT NULL CHECK (new_load_value BETWEEN 0 AND 120),
    new_slide_value integer NOT NULL CHECK (new_slide_value BETWEEN 0 AND 100),
    revision integer NOT NULL,
    actor bigint NOT NULL REFERENCES users,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_waveform_corrections_segment ON waveform_corrections(segment_id, id);

-- 补练卡增加生命周期状态与划程/故障快照：
-- end_tick/verdict 在派发时记录依据、签收时刷新为签收时刻的结论；
-- status=pending 待签，accepted 已签收（快照永久保留），withdrawn 重算后撤卡。
ALTER TABLE drill_cards ADD COLUMN IF NOT EXISTS status text NOT NULL DEFAULT 'pending';
ALTER TABLE drill_cards ADD COLUMN IF NOT EXISTS end_tick integer;
ALTER TABLE drill_cards ADD COLUMN IF NOT EXISTS verdict text
    CHECK (verdict IN ('complete','early_catch','incomplete'));
ALTER TABLE drill_cards ADD COLUMN IF NOT EXISTS withdrawn_at timestamptz;
ALTER TABLE drill_cards ADD COLUMN IF NOT EXISTS withdraw_reason text;
ALTER TABLE drill_cards
    ADD CONSTRAINT drill_cards_status_check CHECK (status IN ('pending','accepted','withdrawn'));

-- 回填既有卡片：已签收的卡置为 accepted，并从当时窗口补快照
UPDATE drill_cards SET status = 'accepted' WHERE accepted_at IS NOT NULL;
UPDATE drill_cards c
   SET end_tick = w.end_tick, verdict = w.verdict
  FROM stroke_windows w
 WHERE c.segment_id = w.segment_id AND c.start_tick = w.start_tick
   AND c.end_tick IS NULL;

-- 一张段卡同一时间至多一个在途/已签收卡；撤卡行保留作历史，之后可重新派卡
ALTER TABLE drill_cards DROP CONSTRAINT IF EXISTS drill_cards_pkey;
ALTER TABLE drill_cards ADD COLUMN id bigint GENERATED ALWAYS AS IDENTITY;
ALTER TABLE drill_cards ADD PRIMARY KEY (id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_drill_cards_active_segment
    ON drill_cards(segment_id) WHERE status IN ('pending','accepted');

-- 重新诊断会整体替换 stroke_windows / decoded_ticks；
-- 卡片的划程与故障以卡上快照为准，不再外键依赖旧窗口行。
ALTER TABLE drill_cards DROP CONSTRAINT IF EXISTS drill_cards_segment_id_start_tick_fkey;

-- 卡片流转事件：派发、签收、撤卡、并发中间态后恢复
CREATE TABLE IF NOT EXISTS drill_card_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    segment_id bigint NOT NULL REFERENCES rowing_segments,
    event text NOT NULL CHECK (event IN ('assigned','accepted','withdrawn','resumed')),
    start_tick integer,
    drill text,
    end_tick integer,
    verdict text,
    reason text,
    detail jsonb,
    actor bigint REFERENCES users,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_drill_card_events_segment ON drill_card_events(segment_id, id);
