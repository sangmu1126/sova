import pytest

from sova.adapters import local_output
from sova.domain.contracts import ContractError


@pytest.mark.parametrize('change', ['rename', 'permissions'])
def test_published_file_is_removed_when_its_directory_changes_during_publication(tmp_path, monkeypatch, change):
    directory = tmp_path / 'output'
    directory.mkdir(mode=0o700)
    previous = directory / 'existing.txt'
    previous.write_text('preserve')
    destination = directory / 'report.json'
    earlier = tmp_path / 'earlier'
    link = local_output.os.link

    def publish_and_change(*args, **kwargs):
        link(*args, **kwargs)
        if change == 'rename':
            directory.rename(earlier)
            directory.mkdir(mode=0o700)
            (directory / destination.name).write_text('outside this publication')
        else:
            directory.chmod(0o750)

    monkeypatch.setattr(local_output.os, 'link', publish_and_change)
    with pytest.raises(ContractError, match='output directory changed'):
        with local_output.new_owned_output(destination, label='Test output') as staged:
            staged.write(b'pinned report')

    if change == 'rename':
        assert destination.read_text() == 'outside this publication'
        previous = earlier / previous.name
    assert previous.read_text() == 'preserve'
    assert list(previous.parent.iterdir()) == [previous]
