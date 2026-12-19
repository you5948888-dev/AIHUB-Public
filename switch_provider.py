#!/usr/bin/env python3
"""
AIHUB 模型提供商切换脚本

使用方法:
    python switch_provider.py                    # 显示当前配置
    python switch_provider.py company_internal   # 切换到公司内网
    python switch_provider.py public             # 切换到公网API
    python switch_provider.py deepseek           # 切换到DeepSeek
    python switch_provider.py mimo               # 切换到MiMo
    python switch_provider.py openai             # 切换到OpenAI
"""

import sys
import yaml
from pathlib import Path


CONFIG_FILE = Path("config/config.yaml")


def load_config():
    """加载配置文件"""
    if not CONFIG_FILE.exists():
        print(f"错误: 配置文件不存在 {CONFIG_FILE}")
        return None

    with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f)


def save_config(config):
    """保存配置文件"""
    with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
        yaml.dump(config, f, allow_unicode=True, default_flow_style=False)


def show_current_config():
    """显示当前配置"""
    config = load_config()
    if not config:
        return

    ai_models = config.get('ai_models', {})
    defaults = ai_models.get('defaults', {})
    current_provider = defaults.get('current_provider', '未配置')

    print("=" * 60)
    print("AIHUB 模型配置")
    print("=" * 60)
    print(f"\n当前提供商: {current_provider}")

    # 显示所有提供商
    providers = ai_models.get('providers', {})
    print("\n可用提供商:")
    for name, provider in providers.items():
        provider_name = provider.get('name', name)
        description = provider.get('description', '')
        print(f"\n  - {name}: {provider_name}")
        print(f"    {description}")

        # 显示模型状态
        models = provider.get('models', {})
        for model_type, model_config in models.items():
            enabled = model_config.get('enabled', False)
            model_name = model_config.get('model_name', '未配置')
            status = "ON" if enabled else "OFF"
            print(f"      {status} {model_type}: {model_name}")

    print("\n" + "=" * 60)


def update_env_provider(provider_name):
    """同步更新 .env 中的 AI_PROVIDER。

    运行时对话/RAG 路径读取的是环境变量 AI_PROVIDER（见 app/core/provider_settings.py），
    只改 config/config.yaml 不会影响实际调用，因此这里必须双写。
    """
    env_file = Path(".env")
    lines = []
    if env_file.exists():
        lines = env_file.read_text(encoding='utf-8').splitlines()

    replaced = False
    for i, line in enumerate(lines):
        if line.startswith("AI_PROVIDER"):
            lines[i] = f"AI_PROVIDER={provider_name}"
            replaced = True
            break
    if not replaced:
        lines.append(f"AI_PROVIDER={provider_name}")

    env_file.write_text("\n".join(lines) + "\n", encoding='utf-8')
    print(f"  已同步 .env: AI_PROVIDER={provider_name}（运行时对话/RAG 路径生效）")


def switch_provider(provider_name):
    """切换提供商"""
    config = load_config()
    if not config:
        return

    # 检查提供商是否存在
    ai_models = config.get('ai_models', {})
    providers = ai_models.get('providers', {})

    if provider_name not in providers:
        print(f"错误: 提供商 '{provider_name}' 不存在")
        print(f"可用的提供商: {', '.join(providers.keys())}")
        return

    # 切换提供商
    if 'defaults' not in ai_models:
        ai_models['defaults'] = {}

    ai_models['defaults']['current_provider'] = provider_name

    # 保存配置
    save_config(config)

    # 同步 .env（运行时实际生效的那一份）
    update_env_provider(provider_name)

    provider_info = providers[provider_name]
    print(f"OK 已切换到提供商: {provider_info.get('name', provider_name)}")
    print(f"  描述: {provider_info.get('description', '')}")

    # 显示启用的模型
    models = provider_info.get('models', {})
    print("\n  启用的模型:")
    for model_type, model_config in models.items():
        if model_config.get('enabled', False):
            print(f"    - {model_type}: {model_config.get('model_name', '')}")

    # 提示配置API密钥
    has_api_key = False
    for model_config in models.values():
        if model_config.get('api_key'):
            has_api_key = True
            break

    if not has_api_key and provider_name not in ['company_internal']:
        print("\n  提示: 请在 config/config.yaml 中配置API密钥")
        print(f"  路径: ai_models.providers.{provider_name}.models.*.api_key")


def main():
    """主函数"""
    if len(sys.argv) < 2:
        show_current_config()
        print("\n使用方法:")
        print("  python switch_provider.py company_internal  # 切换到公司内网")
        print("  python switch_provider.py public            # 切换到公网API")
        print("  python switch_provider.py deepseek          # 切换到DeepSeek")
        print("  python switch_provider.py mimo              # 切换到MiMo")
        print("  python switch_provider.py openai            # 切换到OpenAI")
        return

    provider_name = sys.argv[1]

    if provider_name in ['-h', '--help', 'help']:
        print(__doc__)
        return

    switch_provider(provider_name)


if __name__ == "__main__":
    main()
