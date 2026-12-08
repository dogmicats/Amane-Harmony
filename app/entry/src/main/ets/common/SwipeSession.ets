import { MediaItem } from './Types';
import { ActorItem } from '../ext/actors/ActorTypes';

/**
 * 通用快选卡片页的跨页会话桥（支持 #1 稍后再看/选片、#4 演员发现、#5 每日推荐）。
 *
 * 通过静态内存槽交接已加载列表，避免 router params 序列化大数组，做到 0ms 秒开。
 */
export interface MediaSwipeLaunch {
  /** 'watch_later_clean' | 'pick_to_watch' | 'daily_rec' */
  mode: string;
  title: string;
  items: MediaItem[];
  total: number;
  /** 每日推荐等场景的每片推荐理由：id -> 文案。 */
  reasons?: Map<number, string>;
  /** 可选分页 URL 模板（含 `{offset}` 占位符）；空串 = 不分页。 */
  pageUrlTemplate?: string;
  /** 分页返回格式：'browse'（默认）或 'facet'。 */
  pageKind?: string;
  /** 可选扩展筛选上下文。 */
  triageLibId?: number;
  triageScope?: string;
  triageBaseUrl?: string;
}

export interface ActorSwipeLaunch {
  title: string;
  items: ActorItem[];
  total: number;
  /** 可选分页 URL 模板（含 `{offset}` 占位符）；空串 = 不分页。 */
  pageUrlTemplate?: string;
}

export class SwipeSession {
  private static mediaLaunch: MediaSwipeLaunch | undefined = undefined;
  private static actorLaunch: ActorSwipeLaunch | undefined = undefined;
  /** 演员快选页改过收藏后置 true，供 ActorsTab 返回时静默同步心形状态。 */
  static actorDirty: boolean = false;

  static setMediaLaunch(data: MediaSwipeLaunch): void {
    SwipeSession.mediaLaunch = data;
  }

  static takeMediaLaunch(): MediaSwipeLaunch | undefined {
    const d: MediaSwipeLaunch | undefined = SwipeSession.mediaLaunch;
    SwipeSession.mediaLaunch = undefined;
    return d;
  }

  static setActorLaunch(data: ActorSwipeLaunch): void {
    SwipeSession.actorLaunch = data;
  }

  static takeActorLaunch(): ActorSwipeLaunch | undefined {
    const d: ActorSwipeLaunch | undefined = SwipeSession.actorLaunch;
    SwipeSession.actorLaunch = undefined;
    return d;
  }
}
