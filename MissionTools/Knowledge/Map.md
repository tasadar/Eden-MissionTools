# Карта серверного кода

Пути относительно Server. Команда `Mission.ps1 Knowledge -Topic activation` печатает пути для выбранного раздела и все изменившиеся файлы карты. [map.json](map.json) содержит SHA-256 по локальной main на bb04e5b и локальных помощников в ../MissionTools/Audit. Для задачи проверь также diff в своей ветке. Если stale непуст, сначала перечитай изменённые методы, обнови сведения и лишь затем пересчитай соответствующие хеши. Установку проверяй отдельно.

| Ключ | Где начать | Что проверять |
|---|---|---|
| flow | PilotMissionStore, Chains, Career | PilotId, агент, missionId и ID экземпляра. Выдача → принятие → состояние цели → сдача → следующий этап. Для 3019469 цепочка 15102 → 15107 → 15111 → 15116 → 15119. |
| objectives | MissionTrackingRules.Read → MissionTrackingWire | Сопоставь тип цели, ID объекта и порядок сообщений. В уроках 15111 и 15116 ожидается dunTriggerEffectActivated. |
| spawn | установленный JSON → StartMissionRoom → AdvanceMissionReinforcements | Проверяй roomId, required, careerPassive и состав волны. Не суммируй комнаты. Якорь размещения не определяет дистанцию от движущегося пилота. |
| behavior | NpcProfileCatalog, NpcEncounterStore, ScheduleRescueDeparture → AdvanceRescueDeparture | Различай исчезновение, уничтожение, уход и потерю захвата. 12,5 с и 5 с в 15116 являются оценками. |
| activation | CareerEffectTarget → CompleteCareerEffect, RemoteRepairHandler | Для 15111 группа 52, эффект 39, цель 2010. Для 15116 группа 325, эффект 6188, цель 32471. Проверяй реальную команду, успешный цикл и отказ на неподходящей цели. |
| rewards | Offer → Credit → TaxRescueBonus | Отдельно базовая выплата, бонус, книга и налог конкретного получателя. Расчёт (`TestViewer/PAYOUTS.md`). |
| standings | StandingGains, ApplyMissionStanding, MissionStandingRules | История по UTC и названию, доля от расстояния до 10. |
| tests | CareerMissionTests, CareerAuditTests.Recorder | NavaiDisruptionKeepsPirateAndReleasesEscorts, NavaiRepairCompletesBeforeVesselWarpsAway, VirtualPilotReplaysRecorderStage для сверки. |

## The Swap

В 15102–15105 проверь входную комнату через TrackingGates и TracksEntranceGate.
Ожидается TravelTo → GoToGate с ID ворот → DestroyAll → AllObjectivesComplete.
Тест TheSwapTracksTheEntranceGateThenHostiles проверяет четыре варианта. Прогон (`Server/artifacts/swap-gate/pilot/pilots.trx`).
Расхождения по выплатам TQ-001 проверяй отдельно.

## Архивные наблюдения до перехода на форк

- TQ-004 (`TestViewer/Samples/TQ-004/comparison.md`) описывает состояние до правки. Сравни с результатами (`Server/artifacts/tq004-disrupt/validation.txt`). Награда зависит от условий и требует отдельной сверки.
- TQ-005 (`TestViewer/Samples/TQ-005/findings.md`) содержит и старый, и повторный разбор. В прогоне (`Server/artifacts/tq005-repair/validation.txt`) отдельный тест MutadaptiveRemoteRepairTests падал и на старых DLL. Это не разрешение игнорировать его в новой задаче.
- При сбросе сверяй окончательное сохранение, экземпляры и происхождение предметов. Правила в AGENTS.md (`AGENTS.md`) обязательны. Для неоднозначного сброса используй описанное там исключение.
