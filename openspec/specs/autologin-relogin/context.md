# Queue progress and ownership

Account discovery and starting a queued attempt have separate scan budgets. The queue reader remembers the number of the first deferred candidate after a full page of blocked entries. The next eligible scan starts there; a removed candidate, a successful claim, the end of the list or a process restart returns the scan to the head. This cursor is in memory only. A shared start delay pauses the scan without rotating it. The store enforces the timing rules under its file lock.

Each record keeps its identity even when its private file is unreadable, so a matching email cannot redirect an existing binding to another record. An unreadable record is ineligible until repaired. An active lease remains exclusive. A task cancelled before its coroutine starts needs a completion hook to settle its matching lease; the normal coroutine cleanup covers a worker that has started.
