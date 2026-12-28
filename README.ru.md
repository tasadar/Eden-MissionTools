# Eden MissionTools

Локальные инструменты для проверки миссий в Eden. Они помогают сопоставить запись с официального сервера Tranquility (TQ) с поведением Eden, подготовить пилота, проверить исправление и установить изменённые файлы.

В примерах `$EdenRoot` обозначает полный путь к вашей установке Eden. Откройте [проект в VS Code](Eden-MissionTools.code-workspace) или папку `$EdenRoot\Eden-MissionTools` в редакторе. Исходники лежат в [MissionTools](MissionTools/). Для совместимости создайте ссылку Windows по [инструкции](README.md#local-layout).

## С чего начать

Запустите PowerShell 7.3 или новее. Эти команды не меняют мир и не перезапускают сервер.

```powershell
Set-Location $EdenRoot
.\MissionTools\Worktree.ps1 List
.\MissionTools\Mission.ps1 Knowledge -Topic objectives
.\MissionTools\Peek.ps1 json MissionTools\Knowledge\map.json routes objectives
```

Первая команда после перехода в папку показывает рабочие копии Server. Вторая находит исходники, отвечающие за цели миссии, и показывает изменения со времени составления карты. Третья выводит только пути из JSON. Если список `stale` непуст, сверьтесь с текущим кодом.

| Что нужно сделать | С чего начать | Что получится |
|---|---|---|
| Разобрать запись TQ | В индексе TestViewer (`TestViewer/INDEX.md`) найдите попытку и дождитесь завершения анализа. Выполните `Mission.ps1 Context -Run <попытка>` | Сводка `agent.json` и подробности `agent-detail.json` в папке попытки |
| Найти расхождение с Eden | `Mission.ps1 Compare -Run <попытка>`, при наличии результата теста добавьте `-Trx <файл>` | Статистика разрывов в шагах, спорные поля и путь к деталям |
| Подготовить пилота | `Prepare-Mission.ps1 -Run Latest` | Предпросмотр агента, задания, корабля и отношений. Последняя запись определяется по `capture.json.start` |
| Продолжить исправление | `Worktree.ps1 List`, затем `Mission.ps1 Status -Task <имя>` | Текущая рабочая копия, этап задачи и результаты проверок |
| Разобраться в порядке работы | [Workflow.md](MissionTools/Workflow.md) | Полный порядок от проверки записи до проверки игроком и завершения задачи |

В таблицах указаны имена скриптов. Из `$EdenRoot` добавляйте перед ними `.\MissionTools\`, из самой папки со скриптами используйте `.\`. Значения в угловых скобках заменяйте своими. Номера TQ используются повторно, поэтому сверяйте время записи, агента и задание.

## Команды и их последствия

| Инструмент | Для чего нужен |
|---|---|
| [Peek.ps1](MissionTools/Peek.ps1) и [peek.py](MissionTools/peek.py) | Короткий вывод. `find` ищет текст через ripgrep, `read` открывает фрагмент, `json` выбирает поле, `sql` читает SQLite. [Примеры и постраничный вывод](MissionTools/Knowledge/Peek.md) |
| [Mission.ps1](MissionTools/Mission.ps1) и [mission.py](MissionTools/mission.py) | Ведут задачу по записи. Состояние хранится в `artifacts/mission/task-state.json` рабочей копии Server. Действия перечислены ниже |
| [Worktree.ps1](MissionTools/Worktree.ps1) и [worktree_pool.py](MissionTools/worktree_pool.py) | Управляют рабочими копиями Server. `List` показывает их, `Path` находит путь задачи, `Acquire` выделяет копию и ветку, `Release` возвращает копию в пул |
| [Contribution.ps1](MissionTools/Contribution.ps1) и [contribution.py](MissionTools/contribution.py) | Ведут очередь изменений в локальном `Contributions.json`. `List` показывает позиции, `Next` определяет следующую, `Update` сверяет с Git, `Group` объединяет позиции. `Sync` и `Link` читают GitHub для сверки статуса и привязки PR |
| [Prepare-Mission.ps1](MissionTools/Prepare-Mission.ps1) | По умолчанию показывает план. **С ключом `-Apply` может остановить сервер, изменить сохранение и запустить сервер.** Готовит предложение агента, которое игрок принимает сам. Для комплектации корабля есть [пример Venture](MissionTools/examples/Venture.eft) |
| [Stop-MissionServer.ps1](MissionTools/Stop-MissionServer.ps1) и [stop_console.py](MissionTools/stop_console.py) | Отправляют Ctrl+C проверенному процессу и ждут выхода. `-Task` создаёт папку в `Backup-Start`, куда нужно сохранить заменяемые файлы. Дополнительный `-WorldSnapshot` копирует две базы мира |
| [Start-VerifiedEden.ps1](MissionTools/Start-VerifiedEden.ps1) | Запускает Eden через `Start-Eden.cmd`, ждёт `ready`, сверяет сервер, сборку клиента 3662168, путь процесса и загруженную DLL |
| [Test-MissionOffer.ps1](MissionTools/Test-MissionOffer.ps1) | Запускает [probe](MissionTools/probe/) для запроса и принятия задания на отдельной копии сохранения из каталога артефактов. Требует заранее подготовленного снимка |
| [Export-Recorder.ps1](MissionTools/Export-Recorder.ps1) | Проверяет перечень публичных файлов Git-репозитория TestViewer и собирает `Publish\test-viewer.zip` из коммита. Записи и локальные отчёты остаются на компьютере |
| [Get-EdenRoot.ps1](MissionTools/Get-EdenRoot.ps1) | Находит корень установки по `Start-Eden.cmd` при вызове по новому и прежнему пути |

### Действия Mission.ps1

| Действия | Когда использовать |
|---|---|
| `Knowledge`, `Context`, `Compare` | Найти код по теме, обновить сводку без повторного распознавания экрана или посмотреть расхождения |
| `New`, `Status`, `Checkpoint` | Создать задачу по проверенной записи, прочитать её состояние или сохранить заметку. `New` сам выделяет рабочую копию |
| `Replay`, `Test`, `Report` | Прогнать виртуального пилота, запустить целевой тест или разобрать готовый файл результатов TRX. По умолчанию `Test` проверяет одну сборку |
| `Plan`, `Backup`, `Install` | После слияния проверить коммит и хеши, штатно остановить сервер и сохранить заменяемые файлы, затем установить сборку и проверить запуск |
| `Archive` | После слияния сохранить материалы задачи в `Server\artifacts\<имя>\mission` перед возвратом рабочей копии |

Для проверки исправления миссии **до слияния** используйте [порядок установки из ветки задачи](MissionTools/Workflow.md#проверка-миссии-в-игре). Успешный тест и статус `ready` подтверждают техническую проверку. Результат в игре подтверждает игрок.

## Внутренние модули

- [Audit-Recorder.ps1](MissionTools/Audit/Audit-Recorder.ps1) сравнивает записи TQ с ходом теста виртуального пилота. В [Audit](MissionTools/Audit/) модуль `recorder_inputs.py` читает попытки, `recorder_audit.py` сверяет события и TRX, `tracker_checks.py` ищет пропущенные шаги, `recorder_report.py` создаёт `audit.json` и `index.html`. [recorder_reports.py](MissionTools/recorder_reports.py) связывает локальные отчёты с обработкой записей TestViewer.
- [Audit-CareerEvents.ps1](MissionTools/Audit/Audit-CareerEvents.ps1) проверяет карьерные миссии по каталогу клиента и событиям пилота. `career_graph_audit.py` проверяет переходы между целями, `career_events.py` разбирает диалоги, визуальные эффекты и урон. Для повторного отчёта можно передать существующий `-Trx`.
- [Prepare-Pilot.ps1](MissionTools/Audit/Prepare-Pilot.ps1) готовит временные копии тестовых помощников. [Pilot.targets](MissionTools/Audit/Pilot.targets) подключает их и `CareerAuditTests*.cs` к тестовой сборке. Это виртуальный пилот для аудита.
- [prepare](MissionTools/prepare/) работает с игровым пилотом. `Program.cs` управляет планом и применением, `Missions.cs` выбирает агента и задание, `Loadout.cs` отвечает за корабль и модули, `Checks.cs` содержит проверки. [Test-PrepareMission.ps1](MissionTools/prepare/Test-PrepareMission.ps1) проверяет подготовку на синтетическом пилоте в памяти.
- [probe](MissionTools/probe/) содержит отдельную программу проверки выдачи. Она проверяет ID задания, переход от предложения к принятию и появление новой записи в трекере.

## Справочники

| Вопрос | Документ |
|---|---|
| Как читать запись и оценивать свидетельства? | [Recording.md](MissionTools/Knowledge/Recording.md) |
| Как локализовать сбой и проверить исправление? | [Debug.md](MissionTools/Knowledge/Debug.md), [Fix.md](MissionTools/Knowledge/Fix.md), [Tests.md](MissionTools/Knowledge/Tests.md) |
| Где искать обработчик цели, появления NPC или награды? | [Map.md](MissionTools/Knowledge/Map.md) и [map.json](MissionTools/Knowledge/map.json) с путями и контрольными суммами |
| Как вести ветки, сохранять результат и работать с очередью PR? | [Worktrees.md](MissionTools/Knowledge/Worktrees.md) |
| Какая сборка запущена и где находятся данные? | [Runtime.md](MissionTools/Knowledge/Runtime.md) |

## Зависимости и тесты

Проект рассчитан на локальную установку Windows в `$EdenRoot`. PowerShell-скрипты используют Python из среды Codex, Git и `rg`. Для C# нужен локальный .NET 10 SDK. Исходники Server, установленный `EpochServer`, каталог `Data`, записи TestViewer и корневой `Merge-EdenTask.ps1` остаются в Eden. Очередь `MissionTools\Contributions.json` сохраняется локально и исключена из Git вместе с кешами, журналами и результатами сборок.

Запуск тестов инструментов из корня проекта в PowerShell

```powershell
Set-Location $EdenRoot\Eden-MissionTools
$python = (Get-ChildItem "$HOME\.cache\codex-runtimes\*\dependencies\python\python.exe" |
    Select-Object -First 1).FullName
& $python -B -X utf8 -m unittest discover -s .\MissionTools -v
```

[test_peek.py](MissionTools/test_peek.py) проверяет диагностику, [test_worktree_pool.py](MissionTools/test_worktree_pool.py) проверяет пул, [test_contribution.py](MissionTools/test_contribution.py) проверяет очередь. [test_mission.py](MissionTools/test_mission.py) проверяет сценарии установки и читает архивные материалы. Для `test_tracker_regression_in_archived_pilot` нужна исходная запись TQ-002, для `test_evidence` нужны TQ-004 и TQ-005. Обе проверки используют архивный `installed.trx`. Новые попытки с теми же номерами могут относиться к другим заданиям.
