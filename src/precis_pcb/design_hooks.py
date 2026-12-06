"""The design reads of a kind hook, including a number with no board."""

from precis_pcb.design_jobs import JobEdit
from precis_pcb.design_reader import BoardGraphReader


class _MissingBoard:
    """Empty results of design queries for a number that was never a design."""

    def pcb_load(self, number):
        return {
            "board": None,
            "instances": [],
            "nets": [],
            "net_classes": {},
            "route_status": {},
        }

    def pcb_drc_run_stale(self, number, run):
        return False

    def pcb_graph(self, number):
        return {**self.pcb_load(number), "roles": {}, "unconnected": []}

    def pcb_drc_findings_latest(self, number):
        return None, []

    def pcb_route_status(self, number):
        return []

    def pcb_instance_neighbors(self, number, refdes):
        return None

    def pcb_net_members(self, number, name):
        return None

    def pcb_footprints_for(self, number):
        return {}

    def pcb_local_footprints_for(self, number):
        return {}

    def pcb_features_list(self, number):
        return []


def hook_store(store, host, number):
    if isinstance(store, JobEdit) and store.ref_id == number:
        return store
    reader = JobEdit.for_number(host, store, number)
    return reader if reader is not None else _MissingBoard()


def verdict_reader(reader, number):
    """Use the host job or hook's loaded design and its saved catalogue facts."""
    if isinstance(reader, JobEdit):
        reader._one(number)
        return BoardGraphReader(reader.design)
    return None
