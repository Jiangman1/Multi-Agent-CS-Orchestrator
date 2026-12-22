"""仅开发验签工具：生成用于本机 SQLite 演示的 Bearer token。
生产必须接入 OIDC/JWT，不能把本地共享密钥方案当生产认证。
"""
import argparse, json, os, secrets

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--user',required=True)
    p.add_argument('--tenant',default='tenant_yunqiao')
    p.add_argument('--role',choices=['customer','agent','supervisor'],default='customer')
    p.add_argument('--scope',nargs='*',default=[])
    p.add_argument('--department',default='服务中心')
    p.add_argument('--quota',type=int,default=50000,help='supervisor审批额度，单位最小货币单位')
    p.add_argument('--ttl',type=int,default=3600)
    args=p.parse_args()
    secret=os.environ.get('DESK_TOKEN_SECRET')
    if not secret: p.error('请先设置 DESK_TOKEN_SECRET（与启动服务相同，至少32字符）')
    from backend.infrastructure.identity import sign_local
    claims={'sub':args.user,'tenant':args.tenant,'role':args.role,'scope':args.scope,
            'department':args.department,'max_approval_minor':args.quota,'jti':secrets.token_hex(12)}
    print(sign_local(claims,secret,args.ttl))

if __name__=='__main__': main()
