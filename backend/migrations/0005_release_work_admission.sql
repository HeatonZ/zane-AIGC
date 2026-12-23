-- Stable cutover admission phase. Does not bind a release or enable a host.
CREATE TABLE release_work_admission (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    phase TEXT NOT NULL CHECK (phase IN ('open', 'draining', 'sealed')),
    epoch BIGINT NOT NULL CHECK (epoch >= 0),
    operation_id UUID,
    CHECK ((phase = 'open') = (operation_id IS NULL))
);

INSERT INTO release_work_admission (phase, epoch) VALUES ('open', 0);
