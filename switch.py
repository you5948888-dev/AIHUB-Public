#!/usr/bin/env python3
"""
AIHUB 配置切换脚本

使用方法:
    python switch.py company   # 切换到公司内网
    python switch.py public    # 切换到公网
    python switch.py           # 查看当前配置
"""

import sys
import shutil
from pathlib import Path


def show_current():
    """显示当前配置"""
    env_file = Path(".env")
    if not env_file.exists():
        print("错误: .env 文件不存在")
        return

    with open(env_file, 'r', encoding='utf-8') as f:
        for line in f:
            if line.startswith("AI_PROVIDER"):
                provider = line.split("=")[1].strip()
                print(f"当前配置: {provider}")
                break


def switch_to(provider: str):
    """切换配置"""
    source = Path(f".env.{provider}")
    target = Path(".env")

    if not source.exists():
        print(f"错误: .env.{provider} 文件不存在")
        return

    # 备份当前配置
    if target.exists():
        backup = Path(".env.backup")
        shutil.copy(target, backup)

    # 复制新配置
    shutil.copy(source, target)
    print(f"已切换到: {provider}")
    print(f"配置文件: .env.{provider} -> .env")


def main():
    if len(sys.argv) < 2:
        show_current()
        print("\n使用方法:")
        print("  python switch.py company   # 公司内网")
        print("  python switch.py public    # 公网")
        return

    provider = sys.argv[1]

    if provider in ["company", "public"]:
        switch_to(provider)
    else:
        print(f"未知配置: {provider}")
        print("可选: company, public")


if __name__ == "__main__":
    main()
