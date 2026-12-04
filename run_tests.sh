#!/bin/bash
set -e
cd "$(dirname "$0")"

echo "模組重新載入"
make reload
echo "停掉rack-monitor.service"
sudo systemctl stop rack-monitor.service  #reload完會自動開啟rack-monitor.service
echo "執行pytest"
result=0
pytest -v ./tests/ || result=$?
echo "pytest 結束碼：$result"
echo "重啟rack-monitor.service"
sudo systemctl start rack-monitor.service
exit $result