import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { AccessApiError } from "../lib/accessApi";
import {
  postPackage, readPackageReceipt, rejectedPackagePost,
  type PackageIntent, type PackageOperation, type PackageReceipt, type PackageReceiptStore,
} from "../lib/packageSubmission";

type Session = { actor: string; controller: AbortController };

// The portal is keyed by account. Abort old reads/writes on unmount, not their
// durable slots: an aborted write may already have been accepted by the server.
export function usePackageReceipts<T extends PackageReceipt>(store: PackageReceiptStore) {
  const { actor } = store;
  const active = useRef<Session | undefined>(undefined);
  const inFlight = useRef(new Set<string>());
  const [pending, setPending] = useState<PackageIntent[]>([]);
  const [checking, setChecking] = useState<string[]>([]);
  const [recovered, setRecovered] = useState<T[]>([]);
  const [storageWarning, setStorageWarning] = useState("");
  const isActive = () => active.current?.actor === actor;
  useLayoutEffect(() => {
    const session = { actor, controller: new AbortController() };
    active.current = session;
    inFlight.current.clear();
    return () => { active.current = undefined; session.controller.abort(); };
  }, [actor]);

  const refresh = useCallback(() => {
    if (active.current?.actor !== actor) return [];
    try {
      const items = store.list();
      setPending(items);
      return items;
    } catch {
      setStorageWarning("浏览器暂时无法读取提交编号。请先恢复本地存储，不要重复提交。");
      return [];
    }
  }, [actor, store]);

  const finish = useCallback(async (intent: PackageIntent, session: Session) => {
    if (active.current !== session) return false;
    try { return await store.release(intent, session.controller.signal); }
    catch {
      if (active.current === session) setStorageWarning("已收到明确回执，但浏览器未能清理原编号；可再次安全查询。");
      return true;
    } finally { if (active.current === session) refresh(); }
  }, [store, refresh]);

  const reconcile = useCallback(async (intent: PackageIntent, options?: { releaseIfMissing?: boolean }) => {
    const session = active.current;
    if (session?.actor !== actor || inFlight.current.has(intent.runId)) return;
    inFlight.current.add(intent.runId);
    setChecking([...inFlight.current]);
    try {
      if (!store.owns(intent)) { refresh(); return; }
      const result = await readPackageReceipt<T>(actor, intent, session.controller.signal);
      if (!await finish(intent, session) || active.current !== session) return;
      setRecovered(current => [...current.filter(item => item.packageRunId !== intent.runId), result]);
      return result;
    } catch (error) {
      // A mount-time or user-confirmed 404 OBJECT_NOT_FOUND proves the run was never admitted,
      // so release the orphaned slot instead of permanently locking subsequent submissions.
      if (options?.releaseIfMissing && error instanceof AccessApiError && error.status === 404 && error.code === "OBJECT_NOT_FOUND") {
        await finish(intent, session);
      }
    } finally {
      if (active.current === session) {
        inFlight.current.delete(intent.runId);
        setChecking([...inFlight.current]);
      }
    }
  }, [actor, store, finish, refresh]);

  const release = useCallback(async (intent: PackageIntent) => {
    const session = active.current;
    if (session?.actor !== actor) return false;
    return finish(intent, session);
  }, [actor, finish]);

  useEffect(() => {
    for (const intent of refresh()) void reconcile(intent, { releaseIfMissing: true });
    const sync = (event: StorageEvent) => { if (store.includesKey(event.key)) refresh(); };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, [store, refresh, reconcile]);

  function check(packageId: string, operation: PackageOperation) {
    if (!isActive()) throw new Error("账户已切换，本次没有提交。");
    try { store.check({ packageId, operation }); }
    catch (error) {
      refresh();
      if (error instanceof DOMException) throw new Error("无法读取浏览器保存的提交编号，本次没有发送。");
      throw error;
    }
  }

  async function submit(packageId: string, operation: PackageOperation, body: object) {
    check(packageId, operation);
    const session = active.current!;
    let intent: PackageIntent;
    try { intent = await store.reserve({ packageId, operation }, session.controller.signal); }
    catch (error) {
      if (active.current !== session) return;
      refresh();
      if (error instanceof DOMException) throw new Error("无法保存提交编号，本次没有发送。请检查浏览器存储。");
      throw error;
    }
    // Reservation is local and synchronous inside its short shared lock. If the
    // account changed before continuation, a POST has not yet been issued.
    if (active.current !== session) {
      try { await store.release(intent, new AbortController().signal); }
      catch { /* A surviving slot is safer than guessing. */ }
      return;
    }
    let result: T;
    try { result = await postPackage<T>(actor, intent, body, session.controller.signal); }
    catch (error) {
      if (active.current !== session) return;
      if (rejectedPackagePost(error)) { await finish(intent, session); throw error; }
      refresh();
      return reconcile(intent);
    }
    if (active.current !== session) return;
    await finish(intent, session);
    if (active.current === session) return result;
  }

  function accountSignal() {
    const session = active.current;
    if (session?.actor !== actor) throw new Error("账户已切换，已停止查询。");
    return session.controller.signal;
  }
  function readKnown(packageId: string, runId: string) {
    return readPackageReceipt<T>(actor, { packageId, runId }, accountSignal());
  }
  return { isActive, accountSignal, readKnown, pending, checking, recovered, storageWarning, check, submit, reconcile, release,
    dismiss: (id: string) => setRecovered(items => items.filter(item => item.packageRunId !== id)) };
}
