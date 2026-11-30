@echo off
chcp 65001 >nul
cd /d C:\...\скрипты для камер\имя новой папки
python full_gen.py
if errorlevel 1 (
  echo ОШИБКА: скрипт упал, плейлист не трогаем
  exit /b 1
)
git add -A
git diff --cached --quiet
if errorlevel 1 (
  git commit -m "авто-обновление %date% %time%"
  git push
) else (
  echo Изменений нет
)

