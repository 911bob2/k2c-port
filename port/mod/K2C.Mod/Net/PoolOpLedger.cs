// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System.Collections.Generic;

namespace K2C.Mod.Net
{
    /// <summary>
    /// The playing client's own pool spawns and despawns (game messages 111/112) in the order it
    /// sent them. The client applies them at once, the host only when they arrive, so at a
    /// state-hash marker the two sides' pool counts differ by the ones still on their way. The
    /// marker says how many the host had handled (Framing.SampleKey.PeerPoolOps); the rest are
    /// <see cref="Pending"/>. Pure C#: compiled into the stand-alone tests under tests/unit/net.
    /// </summary>
    public sealed class PoolOpLedger
    {
        private struct Op
        {
            public int Pool;
            public int Delta;
        }

        private readonly Queue<Op> _ops = new Queue<Op>();
        private uint _first; // number of the oldest op still in _ops

        /// <summary>Ops recorded so far (the next op's number).</summary>
        public uint Sent => _first + (uint)_ops.Count;

        /// <summary>One op as it is sent: the pool's sync id and +1 (spawn) or -1 (despawn); 0 when unknown.</summary>
        public void Record(int pool, int delta)
        {
            _ops.Enqueue(new Op { Pool = pool, Delta = delta });
            // Without markers nothing is ever confirmed; far more than can be in flight is kept.
            if (_ops.Count > Keep)
            {
                _ops.Dequeue();
                _first++;
            }
        }

        public const int Keep = 4096;

        /// <summary>
        /// Per pool, the net change of the ops the host had not handled when it had handled
        /// <paramref name="handled"/> of them. Forgets the handled ones (markers only move forward).
        /// </summary>
        public Dictionary<int, int> Pending(uint handled)
        {
            while (_ops.Count > 0 && _first < handled)
            {
                _ops.Dequeue();
                _first++;
            }
            if (_first < handled) _first = handled; // the host counted more than we recorded: nothing pending
            var pending = new Dictionary<int, int>();
            foreach (var op in _ops)
            {
                if (op.Delta == 0) continue;
                pending.TryGetValue(op.Pool, out var sum);
                pending[op.Pool] = sum + op.Delta;
            }
            return pending;
        }

        public void Reset()
        {
            _ops.Clear();
            _first = 0;
        }
    }
}
