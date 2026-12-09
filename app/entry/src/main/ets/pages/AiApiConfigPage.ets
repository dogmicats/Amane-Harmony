import { router } from '@kit.ArkUI';
import { setPageFullScreen } from '../common/PageFullscreen';
import { Theme } from '../common/Theme';
import { GlassBack, PageTitle } from '../view/GlassKit';
import {
  AiConfigData, AiConfigPatch, AiModelsResp, AiPriceHintResp, AiTestReq, AiTestResp, LlmProfileItem,
  activateAiProfile, deleteAiProfile, fetchAiConfig, fetchAiModels, fetchAiPriceHint, saveAiConfig, testAiConnection
} from '../common/ChaptersApi';

interface ProviderPreset {
  id: string;
  name: string;
  baseUrl: string;
  models: string[];
  priceIn: string;
  priceOut: string;
}

const PROVIDER_PRESETS: ProviderPreset[] = [
  {
    id: 'deepseek', name: 'DeepSeek 官方（V4）', baseUrl: 'https://api.deepseek.com/v1',
    models: ['deepseek-flash', 'deepseek-v4-pro', 'deepseek-chat', 'deepseek-reasoner'], priceIn: '2.00', priceOut: '8.00'
  },
  {
    id: 'openai', name: 'OpenAI 官方', baseUrl: 'https://api.openai.com/v1',
    models: ['gpt-4o-mini', 'gpt-4.1-mini', 'gpt-4o', 'gpt-4.1'], priceIn: '1.10', priceOut: '4.40'
  },
  {
    id: 'dashscope', name: '通义千问（阿里云百炼）', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    models: ['qwen-plus', 'qwen-turbo', 'qwen-max', 'qwen2.5-72b-instruct'], priceIn: '0.80', priceOut: '2.00'
  },
  {
    id: 'siliconflow', name: '硅基流动（SiliconFlow）', baseUrl: 'https://api.siliconflow.cn/v1',
    models: ['deepseek-ai/DeepSeek-V3', 'Qwen/Qwen2.5-72B-Instruct', 'Qwen/Qwen2.5-32B-Instruct', 'THUDM/glm-4-9b-chat'],
    priceIn: '1.00', priceOut: '2.00'
  },
  {
    id: 'zhipu', name: '智谱 GLM', baseUrl: 'https://open.bigmodel.cn/api/paas/v4',
    models: ['glm-4-flash', 'glm-4-air', 'glm-4-plus'], priceIn: '0.10', priceOut: '0.10'
  },
  {
    id: 'moonshot', name: 'Moonshot（Kimi）', baseUrl: 'https://api.moonshot.cn/v1',
    models: ['moonshot-v1-8k', 'moonshot-v1-32k', 'kimi-k2-0711-preview'], priceIn: '2.00', priceOut: '5.00'
  },
  {
    id: 'openrouter', name: 'OpenRouter 聚合', baseUrl: 'https://openrouter.ai/api/v1',
    models: ['deepseek/deepseek-chat-v3-0324', 'openai/gpt-4o-mini', 'google/gemini-2.5-flash'],
    priceIn: '1.10', priceOut: '3.20'
  },
  {
    id: 'gemini', name: 'Google Gemini（兼容）', baseUrl: 'https://generativelanguage.googleapis.com/v1beta/openai',
    models: ['gemini-2.5-flash', 'gemini-2.0-flash', 'gemini-2.5-pro'], priceIn: '1.10', priceOut: '4.40'
  },
  {
    id: 'volc', name: '火山方舟（豆包）', baseUrl: 'https://ark.cn-beijing.volces.com/api/v3',
    models: ['doubao-1-5-pro-32k-250115', 'deepseek-v3-250324'], priceIn: '0.80', priceOut: '2.00'
  },
  {
    id: 'custom', name: '自定义 OpenAI 兼容接口', baseUrl: '',
    models: [], priceIn: '2.00', priceOut: '8.00'
  }
];

/**
 * 独立「AI 接口配置」页（从「我的」直接进入）：
 * 只负责大模型 API 连接与多组 Profile 管理（服务商、Base URL、API Key、模型、单价与连通性测试）；
 * 剧情拆解策略、存量回填、预算护栏与语义视觉引擎等 AI 具体功能保留在「设置 → AI 与智能分析」。
 */
@Entry
@Component
struct AiApiConfigPage {
  @State loading: boolean = true;
  @State saving: boolean = false;
  @State toast: string = '';

  @State configured: boolean = false;
  @State paused: boolean = false;
  @State baseUrl: string = '';
  @State apiKeyInput: string = '';
  @State apiKeyHint: string = '';
  @State model: string = 'deepseek-chat';
  @State priceIn: string = '1.00';
  @State priceOut: string = '2.00';

  @State profiles: LlmProfileItem[] = [];
  @State activeProfileId: number = 0;
  @State profileName: string = '';
  @State creatingNewProfile: boolean = false;
  @State switchingProfileId: number = 0;

  @State showProviderSheet: boolean = false;
  @State showModelSheet: boolean = false;
  @State modelFilter: string = '';
  @State remoteModels: string[] = [];
  @State modelsLoading: boolean = false;
  @State testing: boolean = false;
  @State testOk: number = 0;
  @State testMsg: string = '';
  @State confirmClearKey: boolean = false;

  @StorageProp('amaneTopInset') topInset: number = 30;
  private clearKeyTimer: number = -1;

  aboutToAppear(): void {
    setPageFullScreen(getContext(this), true);
    this.loadConfig();
  }

  aboutToDisappear(): void {
    if (this.clearKeyTimer >= 0) {
      clearTimeout(this.clearKeyTimer);
      this.clearKeyTimer = -1;
    }
  }

  private flash(msg: string): void {
    this.toast = msg;
    setTimeout(() => {
      this.toast = '';
    }, 2400);
  }

  private matchedProvider(): ProviderPreset {
    const cur: string = this.baseUrl.trim().replace(/\/+$/, '');
    for (let i = 0; i < PROVIDER_PRESETS.length; i++) {
      const p = PROVIDER_PRESETS[i];
      if (p.baseUrl.length > 0 && p.baseUrl === cur) {
        return p;
      }
    }
    return PROVIDER_PRESETS[PROVIDER_PRESETS.length - 1];
  }

  private allModelCandidates(): string[] {
    const out: string[] = [];
    const seen: Set<string> = new Set<string>();
    const p: ProviderPreset = this.matchedProvider();
    for (let i = 0; i < p.models.length; i++) {
      if (!seen.has(p.models[i])) {
        seen.add(p.models[i]);
        out.push(p.models[i]);
      }
    }
    for (let i = 0; i < this.remoteModels.length; i++) {
      if (!seen.has(this.remoteModels[i])) {
        seen.add(this.remoteModels[i]);
        out.push(this.remoteModels[i]);
      }
    }
    if (out.length === 0) {
      out.push('deepseek-chat', 'gpt-4o-mini', 'qwen-plus', 'glm-4-flash', 'gemini-2.5-flash');
    }
    const kw: string = this.modelFilter.trim().toLowerCase();
    if (kw.length === 0) {
      return out;
    }
    const filtered: string[] = [];
    for (let i = 0; i < out.length; i++) {
      if (out[i].toLowerCase().indexOf(kw) >= 0) {
        filtered.push(out[i]);
      }
    }
    return filtered;
  }

  private pickProvider(p: ProviderPreset): void {
    if (p.baseUrl.length > 0) {
      this.baseUrl = p.baseUrl;
      this.priceIn = p.priceIn;
      this.priceOut = p.priceOut;
      if (p.models.length > 0) {
        this.model = p.models[0];
      }
    }
    this.remoteModels = [];
    this.testOk = 0;
    this.testMsg = '';
    this.showProviderSheet = false;
  }

  private applyConfigToForm(cfg: AiConfigData): void {
    this.configured = cfg.llm_configured === true;
    this.paused = cfg.paused === true;
    this.baseUrl = cfg.llm_base_url;
    this.apiKeyHint = cfg.llm_api_key_hint;
    this.apiKeyInput = '';
    this.model = cfg.llm_model;
    this.priceIn = `${cfg.llm_price_in}`;
    this.priceOut = `${cfg.llm_price_out}`;
    this.profiles = Array.isArray(cfg.profiles) ? cfg.profiles : [];
    this.activeProfileId = cfg.active_profile_id !== undefined ? cfg.active_profile_id : 0;
    this.creatingNewProfile = false;
    this.confirmClearKey = false;
    this.profileName = '';
    for (let i = 0; i < this.profiles.length; i++) {
      if (this.profiles[i].id === this.activeProfileId) {
        this.profileName = this.profiles[i].name;
        break;
      }
    }
  }

  private async loadConfig(): Promise<void> {
    this.loading = true;
    try {
      const cfg: AiConfigData = await fetchAiConfig();
      this.applyConfigToForm(cfg);
    } catch (_e) {
      this.flash('读取 AI 接口配置失败，请检查服务端连接');
    }
    this.loading = false;
  }

  private async runConnectionTest(): Promise<void> {
    if (this.testing) {
      return;
    }
    if (this.baseUrl.trim().length === 0) {
      this.testOk = -1;
      this.testMsg = '请先从下拉菜单选择或填写 Base URL';
      return;
    }
    if (this.apiKeyInput.trim().length === 0 && this.apiKeyHint.length === 0) {
      this.testOk = -1;
      this.testMsg = '请先填写 API Key';
      return;
    }
    this.testing = true;
    this.testOk = 0;
    this.testMsg = '正在测试连接与鉴权…';
    try {
      const req: AiTestReq = {
        llm_base_url: this.baseUrl.trim(),
        llm_api_key: this.apiKeyInput.trim(),
        llm_model: this.model.trim().length > 0 ? this.model.trim() : 'deepseek-chat'
      };
      const res: AiTestResp = await testAiConnection(req);
      if (res.models !== undefined && res.models.length > 0) {
        this.remoteModels = res.models;
      }
      if (res.ok) {
        this.testOk = 1;
        const ms: number = res.latency_ms === undefined ? 0 : res.latency_ms;
        const mCnt: number = this.remoteModels.length;
        this.testMsg = `连接成功 · ${ms}ms${mCnt > 0 ? ` · 已获取 ${mCnt} 个可用模型` : ''}`;
      } else {
        this.testOk = -1;
        this.testMsg = res.error !== undefined && res.error.length > 0 ? res.error : '连接失败，请检查地址与密钥';
      }
    } catch (_e) {
      this.testOk = -1;
      this.testMsg = '请求测试接口失败，请确认服务端在线';
    }
    this.testing = false;
  }

  private async pullModels(): Promise<void> {
    if (this.modelsLoading) {
      return;
    }
    if (this.baseUrl.trim().length === 0) {
      this.flash('请先选择或填写 Base URL');
      return;
    }
    this.modelsLoading = true;
    try {
      const res: AiModelsResp = await fetchAiModels(this.baseUrl.trim(), this.apiKeyInput.trim());
      if (res.models.length > 0) {
        this.remoteModels = res.models;
        this.flash(`已从服务商拉取 ${res.models.length} 个模型`);
      } else {
        this.flash(res.error !== undefined && res.error.length > 0 ? `拉取失败：${res.error}` : '未返回模型列表，可使用预设或手动输入');
      }
    } catch (_e) {
      this.flash('拉取模型列表失败');
    }
    this.modelsLoading = false;
  }

  private async switchProfile(p: LlmProfileItem): Promise<void> {
    if (this.switchingProfileId > 0) {
      return;
    }
    this.switchingProfileId = p.id;
    try {
      const cfg: AiConfigData = await activateAiProfile(p.id);
      this.applyConfigToForm(cfg);
      this.remoteModels = [];
      this.testOk = 0;
      this.testMsg = '';
      this.flash(`已切换到「${p.name}」`);
    } catch (_e) {
      this.flash('切换配置失败');
    }
    this.switchingProfileId = 0;
  }

  private async removeProfile(p: LlmProfileItem): Promise<void> {
    try {
      await deleteAiProfile(p.id);
      const cfg: AiConfigData = await fetchAiConfig();
      this.applyConfigToForm(cfg);
      this.flash(`已删除配置「${p.name}」`);
    } catch (_e) {
      this.flash('删除配置失败');
    }
  }

  private startNewProfile(): void {
    this.creatingNewProfile = true;
    this.activeProfileId = 0;
    this.profileName = '';
    this.baseUrl = '';
    this.apiKeyInput = '';
    this.apiKeyHint = '';
    this.model = 'deepseek-chat';
    this.priceIn = '1.00';
    this.priceOut = '2.00';
    this.remoteModels = [];
    this.testOk = 0;
    this.testMsg = '';
    this.flash('请填写新 API 信息，点击右上角「保存」即新增');
  }

  private async clearActiveKey(): Promise<void> {
    if (!this.confirmClearKey) {
      this.confirmClearKey = true;
      if (this.clearKeyTimer >= 0) {
        clearTimeout(this.clearKeyTimer);
      }
      this.clearKeyTimer = setTimeout(() => {
        this.confirmClearKey = false;
        this.clearKeyTimer = -1;
      }, 3500);
      return;
    }
    if (this.clearKeyTimer >= 0) {
      clearTimeout(this.clearKeyTimer);
      this.clearKeyTimer = -1;
    }
    this.confirmClearKey = false;
    try {
      const cfg: AiConfigData = await saveAiConfig({ llm_api_key: '__CLEAR__' });
      this.applyConfigToForm(cfg);
      this.testOk = 0;
      this.testMsg = '';
      this.flash('已清空当前 API Key，搜索将自动回落为基础搜索');
    } catch (_e) {
      this.flash('清空失败');
    }
  }

  private async saveApi(): Promise<void> {
    if (this.saving) {
      return;
    }
    this.saving = true;
    try {
      const patch: AiConfigPatch = {
        llm_base_url: this.baseUrl.trim(),
        llm_model: this.model.trim(),
        llm_price_in: this.priceIn.trim(),
        llm_price_out: this.priceOut.trim(),
        profile_name: this.profileName.trim(),
        save_as_new: this.creatingNewProfile
      };
      if (!this.creatingNewProfile && this.activeProfileId > 0) {
        patch.profile_id = this.activeProfileId;
      }
      if (this.apiKeyInput.trim().length > 0) {
        patch.llm_api_key = this.apiKeyInput.trim();
      }
      const cfg: AiConfigData = await saveAiConfig(patch);
      this.applyConfigToForm(cfg);
      this.flash(patch.save_as_new ? '已新增并启用该 AI 接口配置' : 'AI 接口配置已保存');
    } catch (_e) {
      this.flash('保存失败');
    }
    this.saving = false;
  }

  @Builder
  FieldLabel(t: string) {
    Text(t)
      .fontSize(11)
      .fontColor(Theme.TEXT_DIM)
      .margin({ top: 6, bottom: 2 })
  }

  build() {
    Stack({ alignContent: Alignment.Bottom }) {
      Column() {
        Row({ space: 10 }) {
          GlassBack({ scrim: true })
          PageTitle({ text: 'AI 接口配置', fs: 18 })
          Blank()
          Text(this.saving ? '保存中…' : '保存')
            .fontSize(13)
            .fontWeight(FontWeight.Medium)
            .fontColor(Theme.ON_ACCENT)
            .padding({ left: 14, right: 14, top: 6, bottom: 6 })
            .backgroundColor(Theme.ACCENT)
            .borderRadius(15)
            .onClick(() => {
              this.saveApi();
            })
        }
        .width('100%')
        .padding({ left: 14, right: 14, top: this.topInset + 8, bottom: 10 })
        .alignItems(VerticalAlign.Center)

        if (this.loading) {
          Column() {
            LoadingProgress().width(28).height(28).color(Theme.ACCENT)
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
        } else {
          Scroll() {
            Column({ space: 14 }) {
              // 顶部状态总览条
              Row({ space: 11 }) {
                Stack() {
                  SymbolGlyph($r('sys.symbol.wand_and_stars'))
                    .fontSize(18)
                    .fontColor([this.configured && !this.paused ? '#6EE7B7' : Theme.ACCENT_INK])
                }
                .width(38)
                .height(38)
                .borderRadius(12)
                .backgroundColor(this.configured && !this.paused ? '#1E34D399' : Theme.accentAlpha(0.16))

                Column({ space: 3 }) {
                  Row({ space: 6 }) {
                    Text(this.configured
                      ? (this.paused ? 'API 已配置（当前已暂停）' : 'AI 接口已就绪')
                      : '尚未配置大模型 API')
                      .fontSize(14)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(Theme.TEXT)
                    if (this.configured && !this.paused && this.model.length > 0) {
                      Text(this.model)
                        .fontSize(10)
                        .fontColor('#6EE7B7')
                        .padding({ left: 6, right: 6, top: 1.5, bottom: 1.5 })
                        .backgroundColor('#1E34D399')
                        .borderRadius(6)
                        .maxLines(1)
                        .constraintSize({ maxWidth: 130 })
                        .textOverflow({ overflow: TextOverflow.Ellipsis })
                    }
                  }
                  Text(this.configured
                    ? 'AI 语义搜片、字幕剧情拆解与轻小说生成均已可用'
                    : '未配置时搜索将自动使用基础搜索；填写任意 OpenAI 兼容 API 即可解锁 AI 搜片与剧情拆解')
                    .fontSize(11)
                    .fontColor(Theme.TEXT_DIM)
                    .lineHeight(16)
                }
                .alignItems(HorizontalAlign.Start)
                .layoutWeight(1)
              }
              .width('100%')
              .padding(14)
              .backgroundColor(Theme.CARD)
              .linearGradient({
                angle: 135,
                colors: [[this.configured && !this.paused ? '#1A34D399' : Theme.accentAlpha(0.12), 0.0], ['#00000000', 0.72]]
              })
              .borderRadius(14)
              .border({ width: 0.75, color: this.configured && !this.paused ? '#4434D399' : Theme.inkAlpha(0.28) })

              // 主 API 配置卡（多组切换 + 服务商 + Key + 模型 + 单价 + 测试）
              Column({ space: 6 }) {
                Row({ space: 8 }) {
                  Text('OpenAI 兼容接口（LLM API）')
                    .fontSize(13.5)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(Theme.TEXT)
                    .layoutWeight(1)
                  Text('+ 新增 API')
                    .fontSize(11)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(Theme.ACCENT_INK)
                    .padding({ left: 9, right: 9, top: 4, bottom: 4 })
                    .backgroundColor(Theme.accentAlpha(0.16))
                    .border({ width: 0.6, color: Theme.inkAlpha(0.35) })
                    .borderRadius(10)
                    .onClick(() => {
                      this.startNewProfile();
                    })
                }
                .width('100%')
                .alignItems(VerticalAlign.Center)

                if (this.profiles.length > 0) {
                  this.FieldLabel(`已保存的配置（点按一键切换，共 ${this.profiles.length} 组）`)
                  Column({ space: 6 }) {
                    ForEach(this.profiles, (pr: LlmProfileItem) => {
                      Row({ space: 8 }) {
                        Column({ space: 2 }) {
                          Row({ space: 6 }) {
                            Text(pr.name.length > 0 ? pr.name : pr.model)
                              .fontSize(12.5)
                              .fontWeight(FontWeight.Medium)
                              .fontColor(this.activeProfileId === pr.id && !this.creatingNewProfile
                                ? Theme.ACCENT_INK : Theme.TEXT)
                              .maxLines(1)
                              .textOverflow({ overflow: TextOverflow.Ellipsis })
                            if (this.activeProfileId === pr.id && !this.creatingNewProfile) {
                              Text('当前')
                                .fontSize(9)
                                .fontWeight(FontWeight.Medium)
                                .fontColor(Theme.ON_ACCENT)
                                .padding({ left: 5, right: 5, top: 1, bottom: 1 })
                                .backgroundColor(Theme.ACCENT)
                                .borderRadius(5)
                            }
                          }
                          Text(`${pr.model} · ${pr.api_key_hint.length > 0 ? pr.api_key_hint : '未设密钥'}`)
                            .fontSize(10.5)
                            .fontColor(Theme.TEXT_FAINT)
                            .maxLines(1)
                            .textOverflow({ overflow: TextOverflow.Ellipsis })
                        }
                        .alignItems(HorizontalAlign.Start)
                        .layoutWeight(1)

                        if (this.switchingProfileId === pr.id) {
                          LoadingProgress().width(14).height(14).color(Theme.ACCENT)
                        } else if (this.profiles.length > 1) {
                          Text('✕')
                            .fontSize(11)
                            .fontColor(Theme.TEXT_FAINT)
                            .padding({ left: 8, right: 4, top: 6, bottom: 6 })
                            .onClick(() => {
                              this.removeProfile(pr);
                            })
                        }
                      }
                      .width('100%')
                      .padding({ left: 11, right: 10, top: 8, bottom: 8 })
                      .backgroundColor(this.activeProfileId === pr.id && !this.creatingNewProfile
                        ? Theme.accentAlpha(0.16) : Theme.BG_RAISED)
                      .border({
                        width: 0.7,
                        color: this.activeProfileId === pr.id && !this.creatingNewProfile
                          ? Theme.inkAlpha(0.45) : '#18FFFFFF'
                      })
                      .borderRadius(10)
                      .onClick(() => {
                        if (this.activeProfileId !== pr.id || this.creatingNewProfile) {
                          this.switchProfile(pr);
                        }
                      })
                    }, (pr: LlmProfileItem) => `ap-${pr.id}-${this.activeProfileId}-${this.creatingNewProfile}-${pr.name}-${pr.model}`)
                  }
                  .width('100%')
                }

                this.FieldLabel(this.creatingNewProfile ? '新配置名称（留空自动按服务商与模型命名）' : '配置名称（可选，方便在列表区分）')
                TextInput({ text: this.profileName, placeholder: '例如：DeepSeek 主力 / Gemini 备用' })
                  .fontSize(12.5)
                  .fontColor(Theme.TEXT)
                  .backgroundColor(Theme.BG_RAISED)
                  .borderRadius(10)
                  .onChange((v: string) => { this.profileName = v; })

                this.FieldLabel('服务商 / Base URL（下拉快捷选择，也可下方手动修改）')
                Row({ space: 8 }) {
                  Text(this.matchedProvider().name)
                    .fontSize(13)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(Theme.TEXT)
                    .layoutWeight(1)
                  Text('选择服务商 ▾')
                    .fontSize(11.5)
                    .fontColor(Theme.ACCENT_INK)
                }
                .width('100%')
                .padding({ left: 12, right: 12, top: 10, bottom: 10 })
                .backgroundColor(Theme.BG_RAISED)
                .border({ width: 0.6, color: Theme.inkAlpha(0.32) })
                .borderRadius(10)
                .onClick(() => {
                  this.showProviderSheet = true;
                })

                TextInput({ text: this.baseUrl, placeholder: 'https://api.deepseek.com/v1' })
                  .fontSize(12.5)
                  .fontColor(Theme.TEXT)
                  .backgroundColor(Theme.BG_RAISED)
                  .borderRadius(10)
                  .onChange((v: string) => { this.baseUrl = v; })

                Row({ space: 8 }) {
                  Text(`API Key${this.apiKeyHint.length > 0 ? `（已保存：${this.apiKeyHint}）` : ''}`)
                    .fontSize(11)
                    .fontColor(Theme.TEXT_DIM)
                    .layoutWeight(1)
                  if (this.apiKeyHint.length > 0 && !this.creatingNewProfile) {
                    Text(this.confirmClearKey ? '再点一次清空' : '清空密钥')
                      .fontSize(10.5)
                      .fontColor(this.confirmClearKey ? '#FF7875' : Theme.TEXT_FAINT)
                      .onClick(() => {
                        this.clearActiveKey();
                      })
                  }
                }
                .width('100%')
                .margin({ top: 6, bottom: 2 })

                TextInput({ text: this.apiKeyInput, placeholder: this.apiKeyHint.length > 0 ? '留空保持已保存密钥' : 'sk-...' })
                  .type(InputType.Password)
                  .fontSize(12.5)
                  .fontColor(Theme.TEXT)
                  .backgroundColor(Theme.BG_RAISED)
                  .borderRadius(10)
                  .onChange((v: string) => { this.apiKeyInput = v; })

                this.FieldLabel('模型名称（可下拉选择、拉取在线列表，或直接手输）')
                Row({ space: 8 }) {
                  TextInput({ text: this.model, placeholder: 'deepseek-chat' })
                    .fontSize(12.5)
                    .fontColor(Theme.TEXT)
                    .backgroundColor(Theme.BG_RAISED)
                    .borderRadius(10)
                    .layoutWeight(1)
                    .onChange((v: string) => { this.model = v; })
                  Text('选择模型 ▾')
                    .fontSize(11.5)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(Theme.ACCENT_INK)
                    .padding({ left: 11, right: 11, top: 10, bottom: 10 })
                    .backgroundColor(Theme.accentAlpha(0.18))
                    .border({ width: 0.6, color: Theme.inkAlpha(0.38) })
                    .borderRadius(10)
                    .onClick(() => {
                      this.modelFilter = '';
                      this.showModelSheet = true;
                    })
                }
                .width('100%')
                .alignItems(VerticalAlign.Center)

                Row({ space: 10 }) {
                  Column({ space: 2 }) {
                    this.FieldLabel('输入单价（¥/百万 tok）')
                    TextInput({ text: this.priceIn })
                      .fontSize(12.5)
                      .fontColor(Theme.TEXT)
                      .backgroundColor(Theme.BG_RAISED)
                      .borderRadius(10)
                      .onChange((v: string) => { this.priceIn = v; })
                  }.layoutWeight(1).alignItems(HorizontalAlign.Start)

                  Column({ space: 2 }) {
                    this.FieldLabel('输出单价（¥/百万 tok）')
                    TextInput({ text: this.priceOut })
                      .fontSize(12.5)
                      .fontColor(Theme.TEXT)
                      .backgroundColor(Theme.BG_RAISED)
                      .borderRadius(10)
                      .onChange((v: string) => { this.priceOut = v; })
                  }.layoutWeight(1).alignItems(HorizontalAlign.Start)
                }.width('100%')

                Row({ space: 8 }) {
                  Text('单位：人民币 元 / 1M tokens（DeepSeek 官方自动识峰谷 5 折与缓存 2% 折算）')
                    .fontSize(10)
                    .fontColor(Theme.TEXT_FAINT)
                    .layoutWeight(1)
                  Text('按模型填参考价')
                    .fontSize(10.5)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(Theme.ACCENT_INK)
                    .padding({ left: 8, right: 8, top: 4, bottom: 4 })
                    .backgroundColor(Theme.accentAlpha(0.14))
                    .border({ width: 0.5, color: Theme.inkAlpha(0.32) })
                    .borderRadius(8)
                    .onClick(() => {
                      fetchAiPriceHint(this.model.trim(), this.baseUrl.trim())
                        .then((h: AiPriceHintResp) => {
                          if (h.ok) {
                            this.priceIn = h.price_in.toFixed(2);
                            this.priceOut = h.price_out.toFixed(2);
                            this.testMsg = `${h.note}：输入 ¥${this.priceIn} / 输出 ¥${this.priceOut} 每百万 tok`;
                            this.testOk = 1;
                          }
                        })
                        .catch(() => {});
                    })
                }
                .width('100%')
                .alignItems(VerticalAlign.Center)
                .margin({ top: 4 })

                Row({ space: 8 }) {
                  Row({ space: 6 }) {
                    if (this.testing) {
                      LoadingProgress().width(14).height(14).color(Theme.ON_ACCENT)
                    }
                    Text(this.testing ? '测试中…' : '测试连接')
                      .fontSize(12)
                      .fontWeight(FontWeight.Medium)
                      .fontColor(Theme.ON_ACCENT)
                  }
                  .padding({ left: 14, right: 14, top: 8, bottom: 8 })
                  .backgroundColor(Theme.ACCENT)
                  .borderRadius(12)
                  .onClick(() => {
                    this.runConnectionTest();
                  })

                  Text(this.modelsLoading ? '拉取中…' : '拉取在线模型')
                    .fontSize(11.5)
                    .fontColor(Theme.TEXT_DIM)
                    .padding({ left: 12, right: 12, top: 8, bottom: 8 })
                    .backgroundColor('#1CFFFFFF')
                    .border({ width: 0.6, color: '#26FFFFFF' })
                    .borderRadius(12)
                    .onClick(() => {
                      this.pullModels();
                    })
                }
                .width('100%')
                .margin({ top: 6 })

                if (this.testMsg.length > 0) {
                  Row({ space: 6 }) {
                    Text(this.testOk === 1 ? '✓' : (this.testOk === -1 ? '✕' : '·'))
                      .fontSize(12)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(this.testOk === 1 ? '#6EE7B7' : (this.testOk === -1 ? '#FF7875' : Theme.TEXT_DIM))
                    Text(this.testMsg)
                      .fontSize(11.5)
                      .fontColor(this.testOk === 1 ? '#6EE7B7' : (this.testOk === -1 ? '#FF9A98' : Theme.TEXT_DIM))
                      .layoutWeight(1)
                  }
                  .width('100%')
                  .padding({ left: 10, right: 10, top: 8, bottom: 8 })
                  .backgroundColor(this.testOk === 1 ? '#1F34D399' : (this.testOk === -1 ? '#24FF4D4F' : '#18FFFFFF'))
                  .borderRadius(10)
                  .margin({ top: 4 })
                }
              }
              .width('100%')
              .padding(14)
              .backgroundColor(Theme.CARD)
              .borderRadius(14)
              .alignItems(HorizontalAlign.Start)

              // 快捷跳转：AI 具体功能在设置页
              Row({ space: 10 }) {
                Column({ space: 2 }) {
                  Text('AI 功能与用量管理')
                    .fontSize(13)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(Theme.TEXT)
                  Text('前往「设置 → AI 与智能分析」管理剧情拆解回填、预算护栏与视觉引擎')
                    .fontSize(10.5)
                    .fontColor(Theme.TEXT_FAINT)
                }
                .alignItems(HorizontalAlign.Start)
                .layoutWeight(1)

                Text('前往 ›')
                  .fontSize(12)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(Theme.ACCENT_INK)
              }
              .width('100%')
              .padding({ left: 14, right: 14, top: 12, bottom: 12 })
              .backgroundColor(Theme.CARD)
              .borderRadius(14)
              .border({ width: 0.6, color: '#1EFFFFFF' })
              .alignItems(VerticalAlign.Center)
              .onClick(() => {
                router.pushUrl({ url: 'pages/SettingsAiPage' });
              })

              Blank().height(36)
            }
            .width('100%')
            .padding({ left: 14, right: 14, top: 4 })
          }
          .layoutWeight(1)
          .scrollBar(BarState.Off)
        }
      }
      .width('100%')
      .height('100%')

      // 服务商选择抽屉
      if (this.showProviderSheet) {
        Column() {
          Column({ space: 10 }) {
            Row() {
              Text('选择 LLM 服务商')
                .fontSize(15)
                .fontWeight(FontWeight.Bold)
                .fontColor('#FFFFFF')
              Blank()
              SymbolGlyph($r('sys.symbol.xmark'))
                .fontSize(14)
                .fontColor(['#B3FFFFFF'])
                .onClick(() => { this.showProviderSheet = false; })
            }.width('100%')

            Scroll() {
              Column({ space: 6 }) {
                ForEach(PROVIDER_PRESETS, (p: ProviderPreset) => {
                  Row({ space: 10 }) {
                    Column({ space: 2 }) {
                      Text(p.name)
                        .fontSize(13)
                        .fontWeight(FontWeight.Medium)
                        .fontColor(this.matchedProvider().id === p.id ? Theme.ACCENT_INK : Theme.TEXT)
                      if (p.baseUrl.length > 0) {
                        Text(p.baseUrl)
                          .fontSize(10.5)
                          .fontColor(Theme.TEXT_FAINT)
                          .maxLines(1)
                          .textOverflow({ overflow: TextOverflow.Ellipsis })
                      }
                    }
                    .alignItems(HorizontalAlign.Start)
                    .layoutWeight(1)

                    if (this.matchedProvider().id === p.id) {
                      SymbolGlyph($r('sys.symbol.checkmark'))
                        .fontSize(14)
                        .fontColor([Theme.ACCENT_INK])
                    }
                  }
                  .width('100%')
                  .padding({ left: 12, right: 12, top: 10, bottom: 10 })
                  .backgroundColor(this.matchedProvider().id === p.id ? Theme.accentAlpha(0.18) : Theme.BG_RAISED)
                  .borderRadius(11)
                  .onClick(() => { this.pickProvider(p); })
                }, (p: ProviderPreset) => `prov-${p.id}-${this.baseUrl}`)
              }
              .width('100%')
            }
            .constraintSize({ maxHeight: 380 })
            .scrollBar(BarState.Off)
          }
          .width('100%')
          .padding(16)
          .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
          .backgroundColor('#EE111018')
          .borderRadius({ topLeft: 20, topRight: 20 })
          .border({ width: 0.75, color: '#2EFFFFFF' })
          .onClick(() => {})
        }
        .width('100%')
        .height('100%')
        .justifyContent(FlexAlign.End)
        .backgroundColor('#88000000')
        .onClick(() => { this.showProviderSheet = false; })
      }

      // 模型名称下拉选择抽屉
      if (this.showModelSheet) {
        Column() {
          Column({ space: 10 }) {
            Row({ space: 8 }) {
              Text('选择模型')
                .fontSize(15)
                .fontWeight(FontWeight.Bold)
                .fontColor('#FFFFFF')
              Blank()
              Text(this.modelsLoading ? '拉取中…' : '刷新在线列表')
                .fontSize(11.5)
                .fontColor(Theme.ACCENT_INK)
                .padding({ left: 10, right: 10, top: 4, bottom: 4 })
                .backgroundColor(Theme.accentAlpha(0.18))
                .borderRadius(10)
                .onClick(() => { this.pullModels(); })
              SymbolGlyph($r('sys.symbol.xmark'))
                .fontSize(14)
                .fontColor(['#B3FFFFFF'])
                .onClick(() => { this.showModelSheet = false; })
            }.width('100%')

            TextInput({ text: this.modelFilter, placeholder: '输入关键词筛选模型…' })
              .fontSize(12.5)
              .fontColor(Theme.TEXT)
              .backgroundColor(Theme.BG_RAISED)
              .borderRadius(10)
              .onChange((v: string) => { this.modelFilter = v; })

            Scroll() {
              Column({ space: 6 }) {
                ForEach(this.allModelCandidates(), (m: string) => {
                  Row() {
                    Text(m)
                      .fontSize(12.5)
                      .fontColor(this.model === m ? Theme.ACCENT_INK : Theme.TEXT)
                      .layoutWeight(1)
                      .maxLines(1)
                      .textOverflow({ overflow: TextOverflow.Ellipsis })
                    if (this.model === m) {
                      SymbolGlyph($r('sys.symbol.checkmark'))
                        .fontSize(13)
                        .fontColor([Theme.ACCENT_INK])
                    }
                  }
                  .width('100%')
                  .padding({ left: 12, right: 12, top: 10, bottom: 10 })
                  .backgroundColor(this.model === m ? Theme.accentAlpha(0.18) : Theme.BG_RAISED)
                  .borderRadius(10)
                  .onClick(() => {
                    this.model = m;
                    this.showModelSheet = false;
                  })
                }, (m: string) => `mdl-${m}-${this.model}-${this.modelFilter}`)
              }
              .width('100%')
            }
            .constraintSize({ maxHeight: 340 })
            .scrollBar(BarState.Off)
          }
          .width('100%')
          .padding(16)
          .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
          .backgroundColor('#EE111018')
          .borderRadius({ topLeft: 20, topRight: 20 })
          .border({ width: 0.75, color: '#2EFFFFFF' })
          .onClick(() => {})
        }
        .width('100%')
        .height('100%')
        .justifyContent(FlexAlign.End)
        .backgroundColor('#88000000')
        .onClick(() => { this.showModelSheet = false; })
      }

      if (this.toast.length > 0) {
        Text(this.toast)
          .fontSize(12)
          .fontColor('#FFFFFF')
          .padding({ left: 16, right: 16, top: 9, bottom: 9 })
          .backgroundColor('#E614141C')
          .borderRadius(18)
          .margin({ bottom: 32 })
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor(Theme.BG)
    .expandSafeArea([SafeAreaType.SYSTEM], [SafeAreaEdge.TOP, SafeAreaEdge.BOTTOM])
  }
}
