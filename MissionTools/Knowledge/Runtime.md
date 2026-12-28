## Установи, какая сборка работает

Источник сведений о запуске — Start-Eden.cmd (`Start-Eden.cmd`). Сверь его с путями процессов.

| Компонент | Где искать |
| --- | --- |
| Работающий сервер из форка | `EpochServer\Eden.Server.exe`, DLL рядом, определения в `EpochServer\content` |
| Лаунчер и клиент | `Play\Eden.Desktop.exe`, `Client\tq\bin64\exefile.exe`, сборка клиента 3662168 |
| Каталог и сохранения | `Data\catalog.sqlite`, `Data\world.sqlite`, `Data\world.sqlite.mods.sqlite` |
| Исходники и тесты | `Server\src`, `Server\tests\Eden.Protocol.Tests`, `Launcher\src` |

**EpochServer — имя каталога установки.** После перехода на объединённую ветку форка игра работает на
стандартном сервере Eden. Исходная установка после перехода использует Established Universe и рынок Progressive.
Сверяй фактические параметры с текущим миром. Номер схемы, учётные записи, ID пилотов и миссий из эпох
не являются данными нового мира. Сборка исходников сама по себе не меняет установленный сервер.
Сверяй SHA, версии загруженных модулей, зависимости и содержимое content перед установкой.
Не перезаписывай весь EpochServer результатом обычного dotnet publish.

Проверка из PowerShell без запуска и остановки процессов

```powershell
Set-Location $EdenRoot
Get-Process -Name Eden.Server,Eden.Desktop,exefile -ErrorAction SilentlyContinue |
    Select-Object Name,Id,Path,StartTime
Invoke-RestMethod 'http://127.0.0.1:26002/api/v1/server' -TimeoutSec 3 |
    Select-Object serverId,clientBuild,worldStatus
```

Для этой установки ожидаются `eden-local`, `3662168`, `ready`. После старта мир загружается не сразу.
Если API недоступен, проверь консоль сервера, путь запуска, каталог данных и занятость портов 5222 и 26000–26003.
