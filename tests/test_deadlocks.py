"""死锁回归测试：同类「持锁再拿同一把锁」的 bug 修过三次（api._init_lock /
SettingsStore.update / _Session.lock），用带超时的线程锁住行为。"""

import threading


def _run_with_timeout(fn, seconds=5) -> bool:
    done = threading.Event()

    def runner():
        try:
            fn()
        finally:
            done.set()

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    return done.wait(seconds)


class TestSettings:

    def test_update_does_not_deadlock(self, data_dir):
        from app.settings import SettingsStore

        st = SettingsStore()
        ok = _run_with_timeout(lambda: st.update({"theme": "paper"}))
        assert ok, "SettingsStore.update 死锁"
        assert st.get().theme == "paper"
        # 连续两次
        ok = _run_with_timeout(lambda: st.update({"theme": "night"}))
        assert ok
        assert st.get().theme == "night"


class TestSessionLock:

    def test_advance_synth_index_is_reentrant(self, store, settings, audio):
        from app.reading import ReadingService, _Session

        rs = ReadingService(store, settings, audio)
        sess = _Session(epoch=1, book_id="x", start_chunk=0)

        def run():
            with sess.lock:
                sess.completed.add(0)
                rs._advance_synth_index(sess)  # 持锁重入

        assert _run_with_timeout(run), "_Session.lock 不可重入（死锁）"
        assert sess.synth_index == 1