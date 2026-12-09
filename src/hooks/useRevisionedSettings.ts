import { useEffect, useState, type FormEvent } from "react";

/** A failed save may already be committed: only an explicit successful read unlocks further writes. */
export function useRevisionedSettings<T>(load: () => Promise<T>, adopt: (current: T) => void, readFallback: string) {
  const [snapshot, setSnapshot] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [needsReconcile, setNeedsReconcile] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  function accept(current: T) { setSnapshot(current); adopt(current); }
  async function read() {
    setLoading(true); setError(""); setNotice("");
    try { accept(await load()); setNeedsReconcile(false); }
    catch (reason) {
      setError(reason instanceof Error ? reason.message : readFallback);
      setNeedsReconcile(true);
    } finally { setLoading(false); }
  }
  useEffect(() => { void read(); }, []);

  function save(valid: boolean, update: (current: T) => Promise<T>, success: (current: T) => string) {
    return async (event: FormEvent) => {
      event.preventDefault();
      if (!snapshot || needsReconcile || !valid) return;
      setSaving(true); setError(""); setNotice("");
      try {
        const current = await update(snapshot);
        accept(current); setNotice(success(current));
      } catch (reason) {
        setNeedsReconcile(true);
        setError((reason instanceof Error ? reason.message : "保存回执未知") + "。请先重新读取配置核对，不要重复提交旧请求。");
      } finally { setSaving(false); }
    };
  }
  return { snapshot, busy: loading || saving, saving, needsReconcile, error, notice, read, save };
}
