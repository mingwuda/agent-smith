const PptxGenJS = require('pptxgenjs');
const pptx = new PptxGenJS();

pptx.defineLayout({ name: 'WIDE', width: 13.33, height: 7.5 });
pptx.layout = 'WIDE';
pptx.author = 'Agnes Desktop Agent';
pptx.title = 'Apache Jena Fuseki 方案可行性分析';

const BG = 'F5F7FA';
const PRIMARY = '1A365D';
const ACCENT = '2B6CB0';
const LIGHT = 'EBF4FF';
const TEXT = '2D3748';

function addSlide(opts = {}) {
  const s = pptx.addSlide();
  s.background = { color: opts.bg || BG };
  if (opts.title) {
    s.addText(opts.title, { x: 0.6, y: 0.4, w: 12, h: 0.8, fontSize: 28, bold: true, color: PRIMARY, fontFace: 'Arial' });
    s.addShape(pptx.ShapeType.rect, { x: 0.6, y: 1.15, w: 2.0, h: 0.04, fill: { color: ACCENT } });
  }
  return s;
}

function addBody(slide, items, opts = {}) {
  const texts = items.map((item, i) => ({
    text: item,
    options: {
      bullet: opts.noBullet ? false : { code: '2022' },
      fontSize: opts.fontSize || 14,
      color: TEXT,
      breakLine: true,
      paraSpaceAfter: 8,
    },
  }));
  slide.addText(texts, { x: 0.6, y: 1.4, w: 12.0, h: 5.5, fontFace: 'Arial', valign: 'top' });
}

function addTable(slide, headers, rows, opts = {}) {
  const colW = opts.colW || headers.map(() => 12.0 / headers.length);
  const data = [];
  data.push(headers.map(h => ({ text: h, options: { bold: true, fill: { color: LIGHT }, color: PRIMARY, fontSize: 13 } })));
  rows.forEach(r => data.push(r.map(c => ({ text: c, options: { fontSize: 12, color: TEXT } }))));
  slide.addTable(data, {
    x: 0.6, y: 1.5, w: 12.0, colW, rowH: [0.5, 0.55],
    border: { type: 'solid', pt: 0.5, color: 'D0D5DD' },
    fontFace: 'Arial',
    valign: 'middle',
  });
}

function addFooter(slide, num, total) {
  slide.addText(`Fuseki 方案可行性  |  ${num} / ${total}`, {
    x: 0.6, y: 7.0, w: 12, h: 0.35, fontSize: 9, color: '718096', fontFace: 'Arial',
  });
}

// 幻灯片总数
const TOTAL = 10;

// ===== 1. 封面 =====
let s = addSlide({ bg: PRIMARY });
s.addText('Apache Jena Fuseki', { x: 0.8, y: 1.8, w: 11.5, h: 1.0, fontSize: 40, bold: true, color: 'FFFFFF', fontFace: 'Arial' });
s.addText('ontology 体系方案可行性分析', { x: 0.8, y: 2.8, w: 11.5, h: 0.6, fontSize: 22, color: 'BEE3F8', fontFace: 'Arial' });
s.addText('快速试用 → 生产环境落地路径  |  2026-12', { x: 0.8, y: 3.6, w: 11.5, h: 0.5, fontSize: 14, color: '90CDF4', fontFace: 'Arial' });
s.addText('基于 Apache Jena 6.x / Fuseki 6.0', { x: 0.8, y: 4.3, w: 11.5, h: 0.4, fontSize: 12, color: '718096', fontFace: 'Arial' });

// ===== 2. 目录 =====
s = addSlide({ title: '目录' });
addBody(s, [
  '1. 方案背景与目标',
  '2. 技术选型对比',
  '3. 运行环境与部署要求',
  '4. 生产化落地路径',
  '5. ontology 集成方案',
  '6. 自然语言查询中间层（NL2SPARQL）',
  '7. 演示环境与验证路径',
  '8. 风险评估与结论',
], { noBullet: true, fontSize: 16 });
addFooter(s, 2, TOTAL);

// ===== 3. 方案背景 =====
s = addSlide({ title: '方案背景与目标' });
addBody(s, [
  '目标：建立一套 ontology 知识体系，支撑结构化数据管理、SPARQL 查询与推理',
  '核心需求：',
  '  • 快速试用（< 1 小时上手）',
  '  • 生产环境稳定运行',
  '  • 多数据集隔离、多业务域管理',
  '  • RDF/OWL/RDFS 原生支持',
  '选型方向：Apache Jena Fuseki —— SPARQL 服务框架 + 嵌入式 RDF 存储',
]);
addFooter(s, 3, TOTAL);

// ===== 4. 技术选型对比 =====
s = addSlide({ title: '技术选型对比' });
addTable(s,
  ['维度', 'Fuseki', 'Neo4j', 'GraphDB'],
  [
    ['图模型', 'RDF/OWL', '属性图 (Cypher)', 'RDF + 属性图混合'],
    ['查询语言', 'SPARQL', 'Cypher', 'SPARQL + Cypher'],
    ['外部依赖', '无（纯 Java）', 'Java + 内存', 'Java，商业版收费'],
    ['内存需求', '≥ 2 GB', '较大', '较大'],
    ['本体支持', '✅ OWL/RDFS/SHACL', '❌', '✅ OWL 推理'],
    ['部署复杂度', '低（单 jar）', '中', '中'],
    ['适用场景', 'ontology / 知识图谱', '关系密集型图', '企业级 RDF'],
  ],
  { colW: [2.2, 3.0, 3.0, 3.8] }
);
addFooter(s, 4, TOTAL);

// ===== 5. 运行环境 =====
s = addSlide({ title: '运行环境与部署要求' });
addTable(s,
  ['项', '要求', '备注'],
  [
    ['JDK 版本', 'Java 11+（11/17/21）', 'Jena 6.x 最低要求'],
    ['操作系统', 'Linux / macOS / Windows', '无 native 依赖'],
    ['内存（最小）', '2 GB', 'TDB2 磁盘模式'],
    ['内存（推荐）', '4 GB', '生产环境 / locmem 模式'],
    ['外部数据库', '无（TDB2 自带）', '可选 MySQL/PostgreSQL'],
    ['网络端口', '默认 3030', '可配置'],
  ],
  { colW: [2.8, 4.0, 5.2] }
);
addFooter(s, 5, TOTAL);

// ===== 6. 生产化路径 =====
s = addSlide({ title: '生产化落地路径' });
addBody(s, [
  '第一步：本地试用（< 1 小时）',
  '  • 下载 apache-jena-fuseki-6.0.0.tar.gz → 解压 → 启动',
  '  • 访问 http://localhost:3030/ 进入 Fuseki UI',
  '',
  '第二步：生产部署（推荐 TDB2 磁盘模式）',
  '  • java -Xmx4g -jar jena-fuseki-6.0.0.jar --tdb2 --dbDir /opt/fuseki/data /ontology --port 3030',
  '  • 启用推理：--reasoner rdfs+owl',
  '',
  '第三步：安全加固',
  '  • Nginx 反向代理 + auth_basic 认证',
  '  • 多数据集隔离：--tdb2 /bizdata --tdb2 /customerdata',
  '  • 监控：SPARQL 端点 /ds 的 /ping 健康检查',
]);
addFooter(s, 6, TOTAL);

// ===== 7. ontology 集成 =====
s = addSlide({ title: 'ontology 集成方案' });
addTable(s,
  ['本体格式', '导入方式', '说明'],
  [
    ['OWL 2', 'curl -X POST --data-binary @ontology.owl .../upload', '最完整的本体描述语言'],
    ['RDF/XML', 'SPARQL LOAD 或 upload 接口', '传统格式，兼容性好'],
    ['Turtle (TTL)', 'PUT /dataset 或 SPARQL LOAD', '推荐，可读性最佳'],
    ['SHACL 约束', 'LOAD <shacl.ttl> + ASK 校验', '数据质量验证'],
    ['推理规则', '--reasoner rdfs+owl 启动参数', '内置 RDFS/OWL Lite 推理'],
  ],
  { colW: [2.4, 4.8, 4.8] }
);
addFooter(s, 7, TOTAL);

// ===== 8. NL2SPARQL 中间层 =====
s = addSlide({ title: '自然语言查询中间层（NL2SPARQL）' });
addBody(s, [
  '核心问题：HR 用户不会写 SPARQL，需要「自然语言 → 本体查询」中间层',
  '',
  '推荐架构：意图模板为主 + LLM 直接生成兜底',
  '  1. LLM 意图分类 + 槽位提取（JSON 结构化输出）',
  '  2. 高频问题（80%）→ 匹配预定义 SPARQL 模板，填槽位执行',
  '  3. 长尾问题（20%）→ LLM 直接生成 SPARQL 兜底',
  '  4. 执行前安全校验：只允许 SELECT/ASK，禁止 INSERT/DELETE',
  '  5. 提交 Fuseki 执行（超时保护 + 行数限制）',
  '',
  '预定义意图模板示例：',
  '  • dept_leader：问某部门负责人是谁',
  '  • dept_members：问某部门/某负责人下有哪些人',
  '  • candidate_search：按条件筛选候选人（学历/职级/技能）',
  '  • policy_query：查人力制度（按制度类型/适用部门）',
  '',
  '实现成本：约 200 行 Python，无需造 NLP 轮子',
]);
addFooter(s, 8, TOTAL);

// ===== 9. 演示环境与验证 =====
s = addSlide({ title: '演示环境与验证路径' });
addBody(s, [
  '在线演示（无需安装）：',
  '  • gdotv 云托管 Fuseki：gdotv.com/databases/apache-jena/',
  '  • 1 分钟上手，含 SPARQL 工作台 + 图可视化',
  '',
  '本地 Docker（生产试用）：',
  '  • docker run -d -p 3030:3030 -v $(pwd)/data:/fuseki/data ghcr.io/opensas/fuseki:latest',
  '',
  '验证步骤：',
  '  1. 加载 ontology → 确认 triple 数量正确',
  '  2. SPARQL 查询 → 确认结果集正确',
  '  3. 启用推理 → 确认推断 triple 正确',
  '  4. 多数据集隔离 → 确认命名空间独立',
  '  5. 重启服务 → 确认 TDB2 数据持久化',
]);
addFooter(s, 9, TOTAL);

// ===== 10. 风险与结论 =====
s = addSlide({ title: '风险评估与结论' });
addBody(s, [
  '主要风险：',
  '  • 数据量 > 百亿 triple 时 TDB2 性能下降 → 升级 GraphDB/Stardog',
  '  • 需要图算法（PageRank/社区发现）→ 叠加 Neo4j',
  '  • 单节点部署，无内置高可用 → Nginx + 多副本或 TDB2 快照备份',
  '',
  '结论：Fuseki 是「快速试用于生产」的最优解之一',
  '  • ✅ 纯 Java 无外部依赖，部署门槛最低',
  '  • ✅ 原生 RDF/OWL/SPARQL 全栈支持',
  '  • ✅ TDB2 磁盘模式可支撑十亿级 triple',
  '  • ✅ 多数据集隔离 + 内置推理引擎',
  '  • ✅ 开源免费（Apache 2.0）',
  '',
  '建议：先用 gdotv 云版验证 ontology 模型 → Docker 本地试用 → 裸跑 + Nginx 生产化',
]);
addFooter(s, 10, TOTAL);

pptx.writeFile({ fileName: '/opt/desktop-agent/reports/fuseki_intro.pptx' })
  .then(() => console.log('OK: /opt/desktop-agent/reports/fuseki_intro.pptx'))
  .catch(err => { console.error(err); process.exit(1); });
