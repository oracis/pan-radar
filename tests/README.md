# 回归验证清单

改完 `relevance()` / `_finalize()` / 数据源配置后，**必须**跑一遍下面四组查询。
它们是历史上真实翻车过的场景，数值是「正常」的参考区间（数据源是活的，
条数会漂 ±10%，但排序和噪声特征不该变）。

## 怎么跑

本地起服务（默认 8931）：

```bash
python panradar.py
```

然后逐条打：

```bash
curl -s "http://127.0.0.1:8931/api/search?main=前端&refresh=1" -o q.json
```

`refresh=1` 会绕过 PanRadar 自己的缓存，直接打上游（每源各自的缓存仍生效）。

聚合看一下分布：

```bash
python - <<'PY'
import json
from collections import Counter
d = json.load(open('q.json', encoding='utf-8'))
it = d.get('items') or []
print('shown=%d' % len(it), dict(Counter(i['cloud'] for i in it)))
print(dict(Counter(i.get('source') for i in it)))
for i in it[:5]:
    print('%7.1f %-7s %s' % (i.get('score') or 0, i['cloud'], (i.get('title') or '')[:50]))
PY
```

## 四组基线

| 查询 | 期望 | 说明 |
| --- | --- | --- |
| `前端` | ~280 条，`quark` 约 240，**磁力 0 条** | 曾出现 24 条成人磁力（「人前端庄」蹭到「前端」）。见 `ADULT_WORDS` |
| `三体` | ~400 条（触顶 limit），头部 score > 170，标题就是「三体」 | 曾因缺词惩罚不足被「三体式沟通」类内容混入 |
| `agent开发` | ~90 条，前 6 条全是 AI Agent 开发课 | 曾出现英文小说（「agent」单独命中） |
| `vibe coding` | 头部必须同时含 `vibe` 和 `coding` | 曾只命中 `coding`，`vibe` 被整词丢掉 |

## 快照样本

`fixtures/*.html` 是当时从 `t.me/s/<channel>?q=...` 抓下来的原始页面，用来证明
**Telegram 已经忽略 `?q=` 搜索参数**（页面里返回的是频道最新 20 条，跟关键词无关）。
这直接决定了自建 PanSou 必须用 `src=plugin`，别改回 `src=all`。样本本身不入库。
