@echo off
chcp 65001 >nul
cd /d "C:\Users\User\Desktop\Скрипты\скрипты для камер\Для репозитория"
if errorlevel 1 (
  echo ОШИБКА: не найдена папка репозитория
  exit /b 1
)
echo. | python full_gen.py
if errorlevel 1 (
  echo ОШИБКА: скрипт упал, плейлист не трогаем
  exit /b 1
)
git add -A
git diff --cached --quiet
if errorlevel 1 (
  git commit -m "avto-obnovlenie %date% %time%"
  git push
) else (
  echo Izmeneniy net
)


