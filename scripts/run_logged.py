"""Run a long command with a log, preserving its real subprocess exit code."""
import argparse
from pathlib import Path
import subprocess
import sys


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--log',type=Path,required=True)
    parser.add_argument('command',nargs=argparse.REMAINDER);args=parser.parse_args()
    command=args.command[1:] if args.command[:1]==['--'] else args.command
    if not command: parser.error('A command is required after --')
    args.log.parent.mkdir(parents=True,exist_ok=True)
    with args.log.open('wb') as stream:
        result=subprocess.run(command,stdout=stream,stderr=subprocess.STDOUT)
    print('Command exit:',result.returncode,'; log:',args.log)
    raise SystemExit(result.returncode)


if __name__=='__main__':main()
