"""
把这个文件中的三个对象，直接替换到你现有主程序即可：
1) class JumpAnalyzerAdvanced
2) def analyze_jumps_advanced
3) def read_device_time

说明：
- 不改导入名单、不改导出字段、不改UI呈现；
- 仅修正“读取时间戳对 + 跳绳/断绳识别”精度；
- 支持 0~400 次/分钟（周期约 0.15~3.0s）。
"""

from statistics import median
import time


class JumpAnalyzerAdvanced:
    TS_UNIT = 0.01
    TS_MOD = 65536

    MIN_CYCLE = 0.13
    MAX_CYCLE = 3.00
    MIN_AIR = 0.02
    MAX_AIR = 1.20
    MIN_STAY = 0.01
    MAX_STAY = 2.50

    def __init__(self, pairs_raw):
        self.raw_pairs = pairs_raw or []
        self.pairs = self._normalize_pairs(self.raw_pairs)
        self.details = []
        self.valid_count = 0
        self.mistake_count = 0
        self.speed_est = 0.0

    @classmethod
    def _unwrap_series(cls, values):
        if not values:
            return []
        out = [int(values[0])]
        offset = 0
        prev = int(values[0])
        for v in values[1:]:
            v = int(v)
            if v < prev:
                offset += cls.TS_MOD
            out.append(v + offset)
            prev = v
        return out

    @classmethod
    def _normalize_pairs(cls, pairs_raw):
        if not pairs_raw:
            return []
        leaves = [int(l) for l, _ in pairs_raw]
        lands = [int(r) for _, r in pairs_raw]
        leaves_u = cls._unwrap_series(leaves)
        lands_u = cls._unwrap_series(lands)
        out = []
        for l, r in zip(leaves_u, lands_u):
            if l > r:
                l, r = r, l
            if l == 0 and r == 0:
                continue
            out.append((l * cls.TS_UNIT, r * cls.TS_UNIT))
        return out

    @staticmethod
    def _robust_center_scale(arr):
        if not arr:
            return 0.0, 0.0
        med = float(median(arr))
        mad = float(median([abs(x - med) for x in arr]))
        sigma = 1.4826 * mad
        return med, sigma

    def _build_features(self):
        feats = []
        if not self.pairs:
            return feats
        base = self.pairs[0][0]
        for i, (leave_t, land_t) in enumerate(self.pairs):
            air = max(0.0, land_t - leave_t)
            if i == 0:
                cycle = 0.0
                stay = 0.0
            else:
                prev_l, prev_r = self.pairs[i - 1]
                cycle = leave_t - prev_l
                stay = leave_t - prev_r
            feats.append({
                "seq": i + 1,
                "time": round(leave_t - base, 4),
                "cycle": round(cycle, 4),
                "stay": round(stay, 4),
                "air": round(air, 4),
                "is_valid": False,
                "status": "未分析",
            })
        return feats

    def _initial_candidates(self, feats):
        idxs = []
        for i, f in enumerate(feats):
            air_ok = self.MIN_AIR <= f["air"] <= self.MAX_AIR
            if i == 0:
                if air_ok:
                    idxs.append(i)
                continue
            if (air_ok and
                self.MIN_STAY <= f["stay"] <= self.MAX_STAY and
                self.MIN_CYCLE <= f["cycle"] <= self.MAX_CYCLE):
                idxs.append(i)
        return idxs

    def _adaptive_filter(self, feats, cand_idx):
        if len(cand_idx) < 2:
            return cand_idx[:]
        cycles = [float(feats[i]["cycle"]) for i in cand_idx if feats[i]["seq"] > 1]
        if len(cycles) < 3:
            return cand_idx[:]

        med_c, sig_c = self._robust_center_scale(cycles)
        abs_tol = max(0.02, min(0.12, 0.22 * med_c))
        robust_tol = 2.8 * sig_c if sig_c > 1e-6 else abs_tol
        tol = max(abs_tol, robust_tol)

        out = []
        for i in cand_idx:
            f = feats[i]
            if f["seq"] == 1:
                out.append(i)
                continue
            cyc = f["cycle"]
            ok = False
            for m in (1, 2, 3):
                if abs(cyc - m * med_c) <= max(tol, 0.18 * m * med_c):
                    ok = True
                    break
            if ok:
                out.append(i)

        if len(out) >= max(2, int(0.6 * len(cand_idx))):
            return out
        return cand_idx[:]

    @staticmethod
    def _deduplicate(feats, idxs, ref_cycle):
        if len(idxs) < 2:
            return idxs
        merged = [idxs[0]]
        min_gap = max(0.06, min(0.12, 0.45 * ref_cycle))
        for i in idxs[1:]:
            dt = feats[i]["time"] - feats[merged[-1]]["time"]
            if dt >= min_gap:
                merged.append(i)
        return merged

    @staticmethod
    def _count_mistakes(valid_times, ref_cycle):
        if len(valid_times) < 2:
            return 0
        mistakes = 0
        for i in range(1, len(valid_times)):
            dt = valid_times[i] - valid_times[i - 1]
            if dt <= 1.45 * ref_cycle:
                continue
            k = int(round(dt / ref_cycle))
            if k >= 2:
                mistakes += (k - 1)
        return max(0, int(mistakes))

    def analyze(self):
        feats = self._build_features()
        if len(feats) < 2:
            return 0, 0, 0.0, feats

        cand = self._initial_candidates(feats)
        if len(cand) < 2:
            for i, f in enumerate(feats):
                f["status"] = "无效（初级过滤未通过）"
                f["is_valid"] = i in cand
            return len(cand), 0, 0.0, feats

        valid = self._adaptive_filter(feats, cand)
        valid_cycles = [feats[i]["cycle"] for i in valid if feats[i]["seq"] > 1]
        if valid_cycles:
            ref_cycle = float(median(valid_cycles))
        else:
            times = [feats[i]["time"] for i in valid]
            ref_cycle = max(self.MIN_CYCLE, min(self.MAX_CYCLE, times[1] - times[0]))

        ref_cycle = max(self.MIN_CYCLE, min(self.MAX_CYCLE, ref_cycle))
        valid = self._deduplicate(feats, valid, ref_cycle)

        valid_cycles = [feats[i]["cycle"] for i in valid if feats[i]["seq"] > 1]
        if valid_cycles:
            ref_cycle = max(self.MIN_CYCLE, min(self.MAX_CYCLE, float(median(valid_cycles))))

        valid_times = [feats[i]["time"] for i in valid]
        mistakes = self._count_mistakes(valid_times, ref_cycle)

        if valid_cycles:
            speed = 60.0 / (sum(valid_cycles) / len(valid_cycles))
        elif len(valid_times) >= 2:
            intervals = [valid_times[i] - valid_times[i - 1] for i in range(1, len(valid_times))]
            speed = 60.0 / (sum(intervals) / len(intervals))
        else:
            speed = 0.0
        speed = float(max(0.0, min(400.0, speed)))

        valid_set = set(valid)
        for i, f in enumerate(feats):
            if i in valid_set:
                f["is_valid"] = True
                f["status"] = "有效"
            elif i in cand:
                f["is_valid"] = False
                f["status"] = "无效（周期异常）"
            else:
                f["is_valid"] = False
                f["status"] = "无效（初级过滤未通过）"

        self.valid_count = len(valid)
        self.mistake_count = mistakes
        self.speed_est = speed
        self.details = feats
        return self.valid_count, self.mistake_count, self.speed_est, feats


def analyze_jumps_advanced(pairs):
    return JumpAnalyzerAdvanced(pairs).analyze()


def read_device_time(dev_id, serial_conn, serial_open, big_endian=True, timeout=5.0):
    """
    建议替换原 read_device_time：
    - 等待并抓取“指定ID帧头”后再按协议取 2000 字节（含ID+SOC+1998字节数据区）；
    - 避免串口缓冲中混入其他设备回包导致错位解析。

    返回: (soc, pairs, success)
    """
    if not serial_open or serial_conn is None:
        return None, [], False

    cmd = bytes([dev_id]) + b'\x52\x65\x61'
    try:
        serial_conn.reset_input_buffer()
    except Exception:
        pass

    try:
        serial_conn.write(cmd)
    except Exception:
        return None, [], False

    # 协议：总长度2000字节，Byte0=ID, Byte1=SOC, 之后为时间戳对
    target_len = 2000
    start = time.time()
    buf = bytearray()

    while time.time() - start < timeout:
        n = serial_conn.in_waiting
        if n > 0:
            buf.extend(serial_conn.read(n))

            # 找到帧头 ID
            pos = buf.find(bytes([dev_id]))
            if pos >= 0 and len(buf) - pos >= target_len:
                frame = bytes(buf[pos:pos + target_len])
                soc = frame[1]
                data_bytes = frame[2:]

                pairs = []
                i = 0
                while i + 3 < len(data_bytes):
                    if big_endian:
                        leave = (data_bytes[i] << 8) | data_bytes[i + 1]
                        land = (data_bytes[i + 2] << 8) | data_bytes[i + 3]
                    else:
                        leave = (data_bytes[i + 1] << 8) | data_bytes[i]
                        land = (data_bytes[i + 3] << 8) | data_bytes[i + 2]
                    if not (leave == 0 and land == 0):
                        pairs.append((leave, land))
                    i += 4

                return soc, pairs, True
        else:
            time.sleep(0.003)

    return None, [], False
