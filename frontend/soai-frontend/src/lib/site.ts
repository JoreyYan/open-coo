// 本公司的配置:公司名、开票主体、域名、默认收货人、产线上的厂家简称……
// 值在 site_config.json(私有,不随开源导出;公开版里是一份全空的,部署的人自己填)。
// 代码里只用这里的名字,不再写死本公司的值。
import raw from '../../site_config.json'

type SiteConfig = {
  API_BASE_URL: string
  ASSISTANT_NAME: string         // ERP 侧边栏里助手的名字(空 = 大飞)
  ASSEMBLY_VENDOR: string        // 组合加工的代工厂简称(产线数据里的公司名含这几个字)
  COMPANY_BRAND: string
  COMPANY_EMAIL_DOMAIN: string   // 只允许这个域名的邮箱注册、登录
  COMPANY_ENTITIES: string[]     // 采购主体,第一个是默认
  COMPANY_SHORT: string
  CORE_VENDOR: string            // 磁芯出厂端那家的简称
  DEFAULT_RECEIVER: string       // 请购/下单默认收货人(飞书选项按这个前缀匹配)
  DEFAULT_LANG?: 'zh' | 'en' | 'auto' // 默认中文; auto 才按浏览器语言
  DEMO_MODE: string              // "1" = 演示站(假数据后端):打开就用演示账号自动进入,不出登录框。生产留空
  FEISHU_DOC_HOST: string
  LOAD_POWER_BRAND: string
  LOGIN_LOGO: string             // 登录页 logo 图片路径(空 = 用 LOGO_TEXT 的方块)
  LOGIN_SUBTITLE: string         // 登录页副标题(空 = ERP + AI COO)
  LOGIN_TITLE: string            // 登录页标题(空 = open-coo)
  LOGO_TEXT: string              // 导航栏左上角方块里的字(空 = 公司简称的第一个字)       // 拉载用的电源设备品牌,状态名里显示
  MATERIAL_APPLY_FORM_URL: string
  PROCUREMENT_APPLY_FORM_URL: string
  PUBLIC_SITE_HOST: string       // 对外域名(不带 https://),成品码二维码、供应商门户地址
  PURCHASE_TABLE_ID: string
  SITE_DESCRIPTION: string
  SITE_TITLE: string
}

export const SITE: SiteConfig = raw as SiteConfig

/** ERP 侧边栏助手的名字 */
export const ASSISTANT_NAME = SITE.ASSISTANT_NAME || '大飞'

/** 导航栏 logo 方块里的字 */
export const LOGO_TEXT = SITE.LOGO_TEXT || Array.from(SITE.COMPANY_SHORT || 'C')[0]

/** 演示站:不要登录框,打开就进 */
export const DEMO_MODE = SITE.DEMO_MODE === '1'

/** 默认采购主体 */
export const DEFAULT_BUYER = SITE.COMPANY_ENTITIES[0] ?? ''

/** 飞书文档链接的示例(输入框占位用) */
export const feishuDocExample = (kind: 'docx' | 'sheets') => `https://${SITE.FEISHU_DOC_HOST || 'xxx.feishu.cn'}/${kind}/...`
