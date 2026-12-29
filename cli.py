import argparse
import json
import socket
import sys
from pathlib import Path

from common import HOME, SOCKET, read, write


def prepare_retry(data):
    # Never re-render finished, published or deliberately cancelled clips.
    failed = [raw for raw,item in data.get('results',{}).items() if item.get('failure')]
    if data['status']!='error' and not (failed and data['status'] in ('review','cleaned')):
        return False
    for raw in failed:
        del data['results'][raw]
    data.update(status='editing' if 'results' in data else 'waiting')
    data.pop('error',None)
    return True


def request(payload):
    with socket.socket(socket.AF_UNIX) as client:
        try:
            client.connect(str(SOCKET))
        except (ConnectionRefusedError,FileNotFoundError):
            raise SystemExit('发布窗口未启动。请先运行 ./studio browser，上传不会新开浏览器。')
        client.sendall((json.dumps(payload)+'\n').encode())
        answer = client.makefile().readline().strip()
        if not answer:
            raise SystemExit('连接中断，请先到作品管理页核对')
        print(answer)
        if payload['action']=='publish' and not answer.startswith(('已提交','已上传')):
            raise SystemExit(1)


def main():
    p = argparse.ArgumentParser(description='直播工作台。录制用 ./studio record，登录用 ./studio browser')
    commands = p.add_subparsers(dest='action')
    for verb in ['status','check','review-check','close','worker','jobs','help']:
        commands.add_parser(verb)
    ops = commands.add_parser('ops')
    ops.add_argument('mode',choices=['enable','disable','queue','report','today','refresh','audit','samples','status'],default='status',nargs='?')
    ops.add_argument('csv',type=Path,nargs='?')
    auto = commands.add_parser('auto')
    auto.add_argument('mode',choices=['status','bind','off','resume','cleanup-on','cleanup-off'],default='status',nargs='?')
    retry = commands.add_parser('retry')
    retry.add_argument('id')
    clip = commands.add_parser('edit')
    clip.add_argument('source',type=Path)
    clip.add_argument('output',type=Path)
    clip.add_argument('--span',nargs=2,type=float)
    clip.add_argument('--ass',type=Path,help='已人工校对的 ASS，仅配合 --span')
    clip.add_argument('--no-subs',action='store_true')
    post = commands.add_parser('publish')
    post.add_argument('file',type=lambda f:str(Path(f).resolve()))
    post.add_argument('--account',required=True,help='目标抖音号，必须与创作者首页一致')
    post.add_argument('--title',required=True)
    post.add_argument('--desc',default='')
    post.add_argument('--submit',action='store_true',help='确认账号和内容后提交，默认仅上传')
    a = p.parse_args()
    if a.action in ('publish','check','review-check','status','close'):
        request(vars(a))
    elif a.action=='ops':
        if a.mode in ('refresh','audit'):
            return request(dict(action=a.mode))
        from operations import command
        try:
            print(command(HOME,a.mode,a.csv))
        except (ValueError,OSError) as exc:
            p.error(str(exc))
    elif a.action=='auto':
        from autopost import configure
        print(configure(a.mode))
    elif a.action=='worker':
        import editor
        editor.worker()
    elif a.action=='edit':
        import editor
        if a.ass and (not a.span or a.no_subs):
            p.error('--ass 必须与 --span 一起使用，不能同时关闭字幕')
        print(json.dumps(editor.render(a.source,a.output,a.span,not a.no_subs,a.ass),ensure_ascii=False))
    elif a.action in ('jobs','retry'):
        for f in (HOME/'queue').glob('*.json'):
            data = read(f)
            if a.action=='retry' and a.id == f.stem and prepare_retry(data):
                write(f,data)
                print('重新排队',f.stem)
                return
            if a.action=='jobs':
                print(f.stem,data['status'],data.get('error',''),data.get('results',''))
        if a.action=='retry':
            raise SystemExit('没有匹配的失败任务')
    else:
        p.print_help()


if __name__=='__main__':
    main()
