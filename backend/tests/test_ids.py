from app.ids import job_name_for, new_task_id, new_ulid, new_user_id, secret_name_for


def test_ulid_shape_and_uniqueness():
    ids = {new_ulid() for _ in range(2000)}
    assert len(ids) == 2000
    for value in ids:
        assert len(value) == 26
        assert value == value.lower()
        assert set(value) <= set("0123456789abcdefghjkmnpqrstvwxyz")


def test_prefixed_ids():
    assert new_user_id().startswith("usr_")
    assert new_task_id().startswith("tsk_")
    assert len(new_user_id()) == 30


def test_kubernetes_names_are_dns_safe():
    task_id = new_task_id()
    job_name = job_name_for(task_id)
    assert job_name.startswith("tm-")
    assert "_" not in job_name
    assert job_name == job_name.lower()
    assert len(job_name) <= 63
    assert secret_name_for(job_name).endswith("-env")
