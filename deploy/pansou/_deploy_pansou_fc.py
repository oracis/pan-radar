"""把自建 PanSou 部署到阿里云 FC（香港，custom runtime + Go 单文件二进制）。

为什么是这条路：
  - FC 的 custom-container 要求镜像在同地域 ACR，而 ACR 个人版实例只能控制台开通；
  - PanSou 官方不发 release，只发 Docker 镜像清单，所以只能自己编译；
  - 编译出来的 Go 单文件正好能塞进 FC custom runtime 的 zip 包，全程不需要 Docker/ACR/VPS。

用法（本机 TLS 会被 RST，请用 ../local_deploy_pansou.py 包一层）：
    set ALIBABA_CLOUD_ACCESS_KEY_ID / ALIBABA_CLOUD_ACCESS_KEY_SECRET
    python _deploy_pansou_fc.py [--binary PATH] [--skip-code]
"""
import os
import sys
import json
import base64
import zipfile
import argparse

from alibabacloud_fc_open20210406.client import Client as FCClient
from alibabacloud_fc_open20210406 import models as fc_models
from alibabacloud_tea_openapi import models as openapi_models
from Tea.exceptions import TeaException

HERE = os.path.dirname(os.path.abspath(__file__))
REGION = 'cn-hongkong'
SERVICE = 'panradar-svc'
FUNCTION = 'pansou'
TRIGGER = 'httpTrigger'
CODE_ZIP = os.path.join(HERE, 'pansou_code.zip')
DEFAULT_BINARY = 'D:/WorkBuddy/build/pansou'

# ---------------------------------------------------------------------------
# 频道与插件：取自 PanSou 官方 docker-compose.yml。
# 先原样跑一遍，再用 /api/health 的 liveness 报告把零产出的踢掉（见 README）。
# ---------------------------------------------------------------------------
CHANNELS = (
    'tgsearchers7,Aliyun_4K_Movies,yunpanx,yp123pan,yunpanxunlei,tianyifc,peccxinpd,gotopan,'
    'PanjClub,baicaoZY,MCPH02,MCPH03,bdwpzhpd,Q66Share,ucwpzy,shareAliyun,Quark_Movies,'
    'XiangxiuNBB,ucquark,xx123pan,yingshifenxiang123,zyfb123,Lsp115,taoxgzy,'
    'Channel_Shares_115,vip115hot,wp123zy,yunpan139,yunpan189,yunpanuc,yydf_hzl,leoziyuan,'
    'yoyokuakeduanju,TG654TG,QukanMovie,yeqingjie_GJG666,movielover8888_film3,Baidu_netdisk,'
    'D_wusun,FLMdongtianfudi,KaiPanshare,rjyxfx,PikPak_Share_Channel,newproductsourcing,'
    'QuarkFree,yunpanNB,kkdj001,xxzlzn,pxyunpanxunlei,jxwpzy,kuakedongman,xiangnikanj,'
    'guoman4K,zdqxm,kduanju,cilidianying,CBduanju,SharePanFilms,dzsgx,BooksRealm,douerpan,'
    'Netdisk_Movies,yunpanquark,ciliziyuanku,jzmm_123pan,wpan8,mqte5,regengguangya,regeng115,'
    'regeng123,yy80986098,pan_guangya,guangyapan_episode,guangya_hdhive,guangyapindao,'
    'quark_res,domgmingapk,dianying4k,tgbokee,ucshare,gokuapan,WFYSFX03,gimy100,gimy115iso,'
    'fcij5,xvth5,xuexiziliaobaibaoku,phzvip,jdbigdiscount,youxigs,zhoulanziyuan,seedhub_pro,'
    'jnjy_5,xxziliao,wpzyk,ruanjianfenxiang77,jpnd5,XunLeiPinDao,a123fxme,WPpindao,kuyupan,'
    'djya5,zh_vip,gdsharing,guangyaya2026,alyp_17362,baidyunpan,yunpans,rbzhwpzy,Panzi88com'
)

PLUGINS = (
    'dyyjpro,duoduo,djgou,feikuai,gaoqing888,hdmoli,haitunsou,hunhepan,ikantv,jutoushe,kkv,'
    'dy4k,libvio,lingjisp,lou1,melost,meitizy,miosou,nyaa,ouge,panlian,pansearch,qqpd,'
    'quark4k,quarksoo,quarktv,sousou,thepiratebay,ting77,wanou,weibo,xb6v,xiaokupan,'
    'xiaozhang,xiaoyu,yingso,yulinshufa,yunso,yunsou,zlxapp,zxzj,rrbt,quarkres,diduan,huban,'
    'labi,muou,shandian,zhizhen,clxiong,cyg,jsnoteclub,duanjuw,dyyj,nsgame,cldi,clmao,susu,'
    'u3c3,5266ys,dygang,leso,btbtlb,aipan,sopanya,hjzhencai,pan365,buerchen,erxiaopan,'
    '488run,woniu'
)

# FC 上按这个形状跑：TG 阶段 4s 硬上限、插件走异步 4s 先返回，总时延 ~8s；
# 缓存落 /tmp（FC 只有 /tmp 可写，实例回收即失效，属于可接受的代价）。
ENV = {
    'PORT': '9000',
    'CHANNELS': CHANNELS,
    'ENABLED_PLUGINS': PLUGINS,
    'CACHE_ENABLED': 'true',
    'CACHE_PATH': '/tmp/pansou-cache',
    'CACHE_MAX_SIZE': '100',
    'CACHE_TTL': '120',
    'ASYNC_PLUGIN_ENABLED': 'true',
    'ASYNC_RESPONSE_TIMEOUT': '4',
    'ASYNC_MAX_BACKGROUND_WORKERS': '20',
    'ASYNC_MAX_BACKGROUND_TASKS': '100',
    'ASYNC_CACHE_TTL_HOURS': '1',
    'PLUGIN_TIMEOUT': '8',
    'PLUGIN_BATCH_TIMEOUT_SECONDS': '5',
    'TG_CHANNEL_REQUEST_TIMEOUT_SECONDS': '4',
    'OPTIMIZE_MEMORY': 'true',
    # 不要开 ENABLE_COMPRESSION：FC 的 HTTP 代理会剥掉 Content-Encoding 头但保留 gzip 响应体，
    # 客户端按明文解析直接炸。压缩交给网关/调用方，PanSou 侧输出纯 JSON。
    'ENABLE_COMPRESSION': 'false',
}

# 直接给 shell 命令而不是 ./pansou：Windows 打的 zip 丢了可执行位，必须现场 chmod。
CMD = ['/bin/sh', '-c', 'chmod +x ./pansou 2>/dev/null || true; exec ./pansou']

MEMORY = 2048
TIMEOUT = 300


def build_zip(binary_path):
    if not os.path.isfile(binary_path):
        sys.exit('找不到二进制：%s（先在 pansou 源码目录交叉编译）' % binary_path)
    size = os.path.getsize(binary_path)
    if size < 5 * 1024 * 1024:
        sys.exit('二进制只有 %d 字节，不像编译成功的产物' % size)
    with zipfile.ZipFile(CODE_ZIP, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        zi = zipfile.ZipInfo('pansou', date_time=(2026, 1, 1, 0, 0, 0))
        zi.external_attr = 0o100755 << 16       # 先给上可执行位，FC 保不住也没关系（有 chmod 兜底）
        zi.compress_type = zipfile.ZIP_DEFLATED
        with open(binary_path, 'rb') as f:
            z.writestr(zi, f.read())
        bz = zipfile.ZipInfo('bootstrap', date_time=(2026, 1, 1, 0, 0, 0))
        bz.external_attr = 0o100755 << 16
        bz.compress_type = zipfile.ZIP_DEFLATED
        with open(os.path.join(HERE, 'bootstrap'), 'rb') as f:
            z.writestr(bz, f.read())
    print('[zip] %s  %.1f MB（源二进制 %.1f MB）' % (
        CODE_ZIP, os.path.getsize(CODE_ZIP) / 1048576.0, size / 1048576.0))


def status_of(e):
    for attr in ('status_code', 'statusCode'):
        v = getattr(e, attr, None)
        if v:
            try:
                return int(v)
            except Exception:
                pass
    d = getattr(e, 'data', None)
    if isinstance(d, dict):
        v = d.get('statusCode') or d.get('status_code')
        if v:
            try:
                return int(v)
            except Exception:
                pass
    import re
    m = re.search(r'statusCode[\":\s]*(\d{3})', str(e)) or re.search(r'code:\s*(\d{3})', str(e))
    return int(m.group(1)) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--binary', default=DEFAULT_BINARY)
    ap.add_argument('--skip-code', action='store_true', help='只改配置，不重传代码包')
    args = ap.parse_args()

    ak = os.environ.get('ALIBABA_CLOUD_ACCESS_KEY_ID', '')
    sk = os.environ.get('ALIBABA_CLOUD_ACCESS_KEY_SECRET', '')
    if not ak or not sk:
        sys.exit('请先设置 ALIBABA_CLOUD_ACCESS_KEY_ID / ALIBABA_CLOUD_ACCESS_KEY_SECRET')

    cfg = openapi_models.Config(access_key_id=ak, access_key_secret=sk)
    cfg.endpoint = 'fc.%s.aliyuncs.com' % REGION
    cfg.read_timeout = 300000      # 上传 14MB 代码包经常超过默认 5s
    cfg.connect_timeout = 15000
    client = FCClient(cfg)

    if not args.skip_code:
        build_zip(args.binary)
        with open(CODE_ZIP, 'rb') as f:
            zip_b64 = base64.b64encode(f.read()).decode('ascii')
        code = fc_models.Code(zip_file=zip_b64)
    else:
        code = None

    crc = fc_models.CustomRuntimeConfig(command=CMD)

    # 服务已存在时 get_service 可能抛 409/403 等非 404 异常，所以直接 create 再把 409 当成功。
    try:
        client.create_service(fc_models.CreateServiceRequest(
            service_name=SERVICE, description='PanRadar 数据源', internet_access=True))
        print('[service] 已创建（含公网访问）')
    except Exception as e:
        if status_of(e) == 409:
            print('[service] %s 已存在' % SERVICE)
            try:
                client.update_service(service_name=SERVICE,
                                      request=fc_models.UpdateServiceRequest(internet_access=True))
            except Exception as e2:
                print('[service] 确保公网访问失败（非致命）:', e2)
        else:
            raise

    up_kwargs = dict(
        runtime='custom',
        handler='dummy.handler',
        memory_size=MEMORY,
        timeout=TIMEOUT,
        ca_port=9000,
        custom_runtime_config=crc,
        environment_variables=ENV,
    )
    if code is not None:
        up_kwargs['code'] = code

    try:
        client.update_function(service_name=SERVICE, function_name=FUNCTION,
                               request=fc_models.UpdateFunctionRequest(**up_kwargs))
        print('[function] 已更新')
    except Exception as e:
        if status_of(e) == 404:
            print('[function] 不存在，创建中...')
            client.create_function(service_name=SERVICE, request=fc_models.CreateFunctionRequest(
                function_name=FUNCTION, **up_kwargs))
            print('[function] 已创建')
        else:
            raise

    try:
        client.get_trigger(service_name=SERVICE, function_name=FUNCTION, trigger_name=TRIGGER)
        print('[trigger] 已存在')
    except Exception as e:
        if status_of(e) == 404:
            client.create_trigger(service_name=SERVICE, function_name=FUNCTION,
                                  request=fc_models.CreateTriggerRequest(
                                      trigger_name=TRIGGER,
                                      trigger_type='http',
                                      trigger_config=json.dumps({
                                          'authType': 'anonymous',
                                          'methods': ['GET', 'POST', 'HEAD', 'OPTIONS'],
                                      })))
            print('[trigger] 已创建')
        else:
            raise

    g = client.get_trigger(service_name=SERVICE, function_name=FUNCTION, trigger_name=TRIGGER)
    url = getattr(g.body, 'url_internet', None) or getattr(g.body, 'url', None)
    print('\n=== PanSou 公网地址 ===')
    print(url)
    print('\n自检：  curl -s "%s/api/health"' % url)
    print('搜索：  curl -s "%s/api/search?kw=%%E4%%B8%%89%%E4%%BD%%93&res=all&src=all"' % url)
    print('DONE')


if __name__ == '__main__':
    main()
