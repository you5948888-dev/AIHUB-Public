# AIHUB 常用命令 (PowerShell)

param(
    [string]$Command = "help"
)

switch ($Command) {
    "help" {
        Write-Host "AIHUB - 企业级 MaaS 平台" -ForegroundColor Cyan
        Write-Host ""
        Write-Host "常用命令:" -ForegroundColor Yellow
        Write-Host "  .\make.ps1 install       - 安装依赖"
        Write-Host "  .\make.ps1 run           - 启动应用"
        Write-Host "  .\make.ps1 test          - 运行测试"
        Write-Host "  .\make.ps1 clean         - 清理缓存"
        Write-Host "  .\make.ps1 switch-company - 切换到公司配置"
        Write-Host "  .\make.ps1 switch-public  - 切换到公网配置"
    }
    "install" {
        Write-Host "安装依赖..." -ForegroundColor Green
        pip install -r requirements.txt
    }
    "run" {
        Write-Host "启动应用..." -ForegroundColor Green
        python app/main.py
    }
    "test" {
        Write-Host "运行测试..." -ForegroundColor Green
        pytest tests/ -v
    }
    "clean" {
        Write-Host "清理缓存..." -ForegroundColor Green
        Get-ChildItem -Path . -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
        Get-ChildItem -Path . -Recurse -Filter "*.pyc" | Remove-Item -Force
        Remove-Item -Path ".pytest_cache" -Recurse -Force -ErrorAction SilentlyContinue
    }
    "switch-company" {
        Write-Host "切换到公司配置..." -ForegroundColor Green
        python switch.py company
    }
    "switch-public" {
        Write-Host "切换到公网配置..." -ForegroundColor Green
        python switch.py public
    }
    default {
        Write-Host "未知命令: $Command" -ForegroundColor Red
        Write-Host "运行 .\make.ps1 help 查看帮助"
    }
}
