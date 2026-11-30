import { FacetMediaItem } from '../ext/facets/FacetTypes';

/**
 * 待下载「要 / 不要」跨页协作会话（仅 self 通道使用）。
 *
 * 解决两件事：
 * 1. 列表页 / 快选页 → 详情页：带上待决影片 ID 队列，详情页点完「要 / 不要」自动切下一部，
 *    不再退回列表逐条重新点开；
 * 2. 详情页 → 返回快选页 / 列表页：同步已在详情页处理过的 id，避免卡片栈里再出现同一部片。
 */
export interface PendingLaunchData {
  kind: string;
  facetId: number;
  title: string;
  sortBy: string;
  order: string;
  keyword: string;
  subOnly: boolean;
  mosaic: string;
  total: number;
  baseOffset: number;
  askTarget: boolean;
  items: FacetMediaItem[];
}

export interface PendingDecidedRecord {
  id: number;
  number: string;
  decision: string;
}

export class PendingQueue {
  private static ids: number[] = [];
  private static cursor: number = 0;
  private static decided: PendingDecidedRecord[] = [];
  private static launchData: PendingLaunchData | undefined = undefined;

  /** 设置当前连续审核队列，startIndex 指向当前打开的那一部。 */
  static setQueue(ids: number[], startIndex: number): void {
    PendingQueue.ids = ids.slice();
    PendingQueue.cursor = startIndex >= 0 && startIndex < PendingQueue.ids.length ? startIndex : 0;
  }

  static clearQueue(): void {
    PendingQueue.ids = [];
    PendingQueue.cursor = 0;
  }

  /** 是否还有下一部可切。 */
  static hasNext(): boolean {
    return PendingQueue.cursor + 1 < PendingQueue.ids.length;
  }

  /** 剩余待审数（不含当前这部）。 */
  static remainingAfterCurrent(): number {
    const rem: number = PendingQueue.ids.length - PendingQueue.cursor - 1;
    return rem > 0 ? rem : 0;
  }

  /** 偷看下一部 id（用于后台预取详情）。 */
  static peekNext(): number {
    const idx: number = PendingQueue.cursor + 1;
    if (idx >= 0 && idx < PendingQueue.ids.length) {
      return PendingQueue.ids[idx];
    }
    return 0;
  }

  /** 推进到下一部并返回其 id；到底则返回 0。 */
  static advance(): number {
    if (PendingQueue.cursor + 1 < PendingQueue.ids.length) {
      PendingQueue.cursor = PendingQueue.cursor + 1;
      return PendingQueue.ids[PendingQueue.cursor];
    }
    return 0;
  }

  /** 把已处理的那一部记下来，供快选页 onPageShow 同步剔除。 */
  static recordDecided(id: number, number: string, decision: string): void {
    if (id <= 0) {
      return;
    }
    PendingQueue.decided.push({ id: id, number: number, decision: decision });
  }

  /** 消费并清空自上次检查以来在详情页决定的记录。 */
  static drainDecided(): PendingDecidedRecord[] {
    if (PendingQueue.decided.length === 0) {
      return [];
    }
    const out: PendingDecidedRecord[] = PendingQueue.decided.slice();
    PendingQueue.decided = [];
    return out;
  }

  /** 快选页入口快照：直接带着已加载列表秒开，不走大体积 router params。 */
  static setLaunch(data: PendingLaunchData): void {
    PendingQueue.launchData = data;
  }

  static takeLaunch(): PendingLaunchData | undefined {
    const d: PendingLaunchData | undefined = PendingQueue.launchData;
    PendingQueue.launchData = undefined;
    return d;
  }
}
