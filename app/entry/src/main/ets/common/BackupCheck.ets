/** 对照 amane-backup/1 内的汇总和逐条数据。只读文件，不请求服务器，也不尝试导入。 */
interface PlaybackRecord {
  position: number;
  duration: number;
  played_at: string;
  finished: number;
}

interface PersonalRecord {
  metadata_id: number;
  number: string;
  favorite_at: string;
  watch_later_at: string;
  rating: number;
  history: PlaybackRecord | null;
  collections: string[];
}

interface BackupDocument {
  format: string;
  exported_at: string;
  count: number;
  counts: Record<string, number>;
  items: PersonalRecord[];
}

export interface BackupCheck {
  ok: boolean;
  title: string;
  detail: string;
}

function problem(detail: string): BackupCheck {
  return { ok: false, title: '备份未通过检查', detail: detail };
}

function validPlay(h: PlaybackRecord): boolean {
  return Number.isFinite(h.position) && Number.isFinite(h.duration) &&
    typeof h.played_at === 'string' && h.played_at.length > 0 &&
    (h.finished === 0 || h.finished === 1);
}

export function checkBackup(text: string): BackupCheck {
  let doc: BackupDocument;
  try {
    doc = JSON.parse(text) as BackupDocument;
  } catch (error) {
    return problem('文件读不完整。请保留旧备份，重新导出一份。');
  }
  if (!doc || doc.format !== 'amane-backup/1' || !doc.counts || !Array.isArray(doc.items) ||
    typeof doc.exported_at !== 'string' || !Number.isFinite(Date.parse(doc.exported_at))) {
    return problem('无法识别这份备份。请选用 Amane-Harmony 导出的原文件。');
  }
  if (doc.count !== doc.items.length) {
    return problem('作品总数和文件内容对不上，请重新导出。');
  }
  let favorites = 0;
  let ratings = 0;
  let history = 0;
  let later = 0;
  let collected = 0;
  let uncertain = 0;
  const ids: Set<number> = new Set<number>();
  const numbers: Set<string> = new Set<string>();
  for (let i = 0; i < doc.items.length; i++) {
    const item = doc.items[i];
    if (!item || !Number.isSafeInteger(item.metadata_id) || item.metadata_id <= 0 ||
      ids.has(item.metadata_id) || typeof item.number !== 'string' ||
      typeof item.favorite_at !== 'string' || typeof item.watch_later_at !== 'string' ||
      !Number.isInteger(item.rating) || item.rating < 0 || item.rating > 5 ||
      !Array.isArray(item.collections) ||
      (item.history !== null && (!item.history || !validPlay(item.history)))) {
      return problem(`第 ${i + 1} 条记录有缺失、重复或格式错误，请重新导出。`);
    }
    ids.add(item.metadata_id);
    const number = item.number.trim();
    if (number.length === 0 || numbers.has(number)) {
      uncertain++;
    }
    numbers.add(number);
    for (let j = 0; j < item.collections.length; j++) {
      if (typeof item.collections[j] !== 'string' || item.collections[j].trim().length === 0) {
        return problem(`第 ${i + 1} 条记录的清单名称有误，请重新导出。`);
      }
    }
    if (!item.favorite_at.length && !item.rating && item.history === null &&
      !item.watch_later_at.length && !item.collections.length) {
      return problem(`第 ${i + 1} 条记录缺少个人数据，请重新导出。`);
    }
    if (item.favorite_at.length > 0) { favorites++; }
    if (item.rating > 0) { ratings++; }
    if (item.history !== null) { history++; }
    if (item.watch_later_at.length > 0) { later++; }
    // 旧版 counts.collections 统计加入清单的作品，同一部入多张清单只算一次。
    if (item.collections.length > 0) { collected++; }
  }
  const c = doc.counts;
  if (c['favorites'] !== favorites || c['ratings'] !== ratings || c['history'] !== history ||
    c['watch_later'] !== later || c['collections'] !== collected) {
    return problem('文件里的分类数量和实际记录对不上。请保留旧备份，重新导出。');
  }
  if (doc.count === 0) {
    return { ok: true, title: '这份备份是空的', detail: '五类记录都是空的。若与你的片库不符，请检查当前连接的服务器。' };
  }
  const summary = `${doc.exported_at.substring(0, 10)} 导出 · 共 ${doc.count} 部\n` +
    `收藏 ${favorites} · 评分 ${ratings} · 观看记录 ${history}\n稍后再看 ${later} · 已加入清单 ${collected} 部`;
  if (uncertain > 0) {
    return { ok: true, title: '数量相符，有作品需要核对',
      detail: summary + '\n有缺少番号或番号重复的作品，换库后可能匹配不准。请保留原库。' };
  }
  return { ok: true, title: '五类记录数量相符', detail: summary };
}
