# AIHUB Makefile

.PHONY: help install test lint run clean db-upgrade db-downgrade db-current

# 默认目标
help:
	@echo "AIHUB - 企业级 MaaS 平台"
	@echo ""
	@echo "常用命令:"
	@echo "  make install    - 安装依赖"
	@echo "  make run        - 启动应用"
	@echo "  make test       - 运行测试"
	@echo "  make lint       - 代码检查"
	@echo "  make clean      - 清理缓存"
	@echo "  make db-upgrade - 数据库升级到最新版本"
	@echo "  make db-downgrade - 数据库回滚上一版"
	@echo "  make db-current - 查看数据库迁移版本"
	@echo "  make switch-company - 切换到公司配置"
	@echo "  make switch-public  - 切换到公网配置"

# 安装依赖
install:
	pip install -r requirements.txt

# 启动应用
run:
	python app/main.py

# 运行测试
test:
	pytest tests/ -v

# 代码检查
lint:
	flake8 app/ --max-line-length=120
	mypy app/

# 清理缓存
clean:
	find . -type d -name __pycache__ -exec rm -rf {} +
	find . -type f -name "*.pyc" -delete
	rm -rf .pytest_cache
	rm -rf .mypy_cache

# 切换配置
switch-company:
	python switch.py company

switch-public:
	python switch.py public

# 格式化代码
format:
	black app/ tests/
	isort app/ tests/

# 生成文档
docs:
	mkdocs build

# Docker构建
docker-build:
	docker build -t aihub .

# Docker运行
docker-run:
	docker-compose up -d

# 初始化数据库（内部走 Alembic upgrade head）
init-db:
	python scripts/init_db.py

# 数据库迁移
db-upgrade:
	python scripts/db_migrate.py upgrade

db-downgrade:
	python scripts/db_migrate.py downgrade

db-current:
	python scripts/db_migrate.py current
