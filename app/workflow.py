from . import events


def next_step(
    state: events.State,
    role: str,
    has_damage_inspection: bool,
    container_number: str,
    pending_documents: int = 0,
) -> dict:
    if role == "manager":
        if state.rent_open:
            return {
                "title": "Примите возврат из аренды",
                "detail": f"Текущий арендатор: {state.tenant or 'не указан'}. После возврата начисление зафиксируется автоматически.",
                "action_url": "#rent",
                "action_label": "Перейти к возврату",
            }
        if state.repair_open:
            return {
                "title": "Дождитесь завершения ремонта",
                "detail": "Следующий шаг выполняет сотрудник терминала. Выдача будет доступна после завершения ремонта.",
            }
        if state.damaged:
            return {
                "title": "Передайте контейнер сотруднику терминала",
                "detail": "Терминал проводит осмотр и ремонт. Менеджер получит возможность выдачи после устранения повреждения.",
            }
        return {
            "title": "Выдайте контейнер в аренду",
            "detail": "Укажите арендатора, ставку и число бесплатных дней.",
            "action_url": "#rent",
            "action_label": "Перейти к выдаче",
        }
    if role == "terminal":
        if state.repair_open:
            return {
                "title": "Завершите открытый ремонт",
                "detail": "Проверьте результат работ и укажите итоговую стоимость.",
                "action_url": "#repair",
                "action_label": "Перейти к завершению",
            }
        if state.damaged and not state.rent_open:
            if has_damage_inspection:
                return {
                    "title": "Начните ремонт по зафиксированному дефекту",
                    "detail": "Осмотр с повреждением уже записан. Укажите подрядчика.",
                    "action_url": "#repair",
                    "action_label": "Перейти к началу ремонта",
                }
            return {
                "title": "Проведите осмотр повреждения",
                "detail": "Опишите дефект и приложите фото, затем можно будет начать ремонт.",
                "action_url": f"/containers/{container_number}/inspection",
                "action_label": "Перейти к осмотру",
            }
        if state.rent_open and state.damaged and not has_damage_inspection:
            return {
                "title": "Проведите осмотр повреждения",
                "detail": "Зафиксируйте внеплановый дефект. После возврата из аренды можно будет начать ремонт.",
                "action_url": f"/containers/{container_number}/inspection",
                "action_label": "Перейти к осмотру",
            }
        if state.rent_open:
            return {
                "title": "Дождитесь возврата из аренды",
                "detail": "Возврат принимает менеджер. Внеплановый осмотр доступен в разделе «Осмотр», ремонт начинается после возврата.",
            }
        return {
            "title": "Работа терминала завершена",
            "detail": "Повреждений и открытого ремонта нет. Следующее движение записывает диспетчер или менеджер.",
        }
    if role == "dispatcher":
        if state.repair_open or state.damaged:
            return {
                "title": "Передайте контейнер сотруднику терминала",
                "detail": "Терминал отвечает за осмотр и ремонт. После завершения контейнер вернётся в рабочий оборот.",
            }
        if state.rent_open:
            return {
                "title": "Следующий шаг у менеджера",
                "detail": "Менеджер принимает возврат из аренды. Диспетчер может продолжать запись движения и загрузки.",
                "action_url": "#events",
                "action_label": "Записать движение",
            }
        return {
            "title": "Запишите следующее движение",
            "detail": "Доступны прибытие, рейс по текущему состоянию и изменение загрузки.",
            "action_url": "#events",
            "action_label": "Перейти к событию",
        }
    if role == "accountant":
        detail = (
            f"По контейнеру есть документы: {pending_documents}. Проверьте их и выполните демонстрационный обмен."
            if pending_documents
            else "После возврата или завершения ремонта здесь появятся документы для обмена."
        )
        return {
            "title": "Проверьте документы контейнера",
            "detail": detail,
            "action_url": f"/documents?container={container_number}",
            "action_label": "Открыть документы",
        }
    return {"title": "Откройте карточку контейнера", "detail": "Проверьте состояние и историю."}
