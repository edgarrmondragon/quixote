"""Export schemas, fields and types through the Arrow PyCapsule interface."""
import gc

import pyarrow as pa
import pytest
import quixote as qe
from runtime_factory import make_runtime

TYPES = [
    (qe.Type.int64, pa.int64()),
    (qe.Type.utf8, pa.string()),
    (qe.Type.large_binary(), pa.large_binary()),
    (qe.Type.decimal128(9, 2), pa.decimal128(9, 2)),
    (qe.Type.timestamp("us", tz="UTC"), pa.timestamp("us", tz="UTC")),
    (qe.Type.time("ms"), pa.time32("ms")),
    (qe.Type.list_(qe.Field("item", qe.Type.int64, nullable=False)),
     pa.list_(pa.field("item", pa.int64(), nullable=False))),
    (qe.Type.struct([qe.Field("a", qe.Type.boolean), qe.Field("b", qe.Type.date32, nullable=False)]),
     pa.struct([pa.field("a", pa.bool_()), pa.field("b", pa.date32(), nullable=False)])),
    (qe.Type.map_(qe.Type.utf8, qe.Type.int64, keys_sorted=True),
     pa.map_(pa.string(), pa.int64(), keys_sorted=True)),
]


@pytest.mark.parametrize("native,expected", TYPES, ids=[str(arrow) for _, arrow in TYPES])
def test_type_and_field_export(native, expected):
    exported = pa.field(native)
    assert (exported.name, exported.type, exported.nullable) == ("", expected, True)
    for nullable in (True, False):
        field = pa.field(qe.Field("x", native, nullable=nullable))
        assert field.equals(pa.field("x", expected, nullable=nullable))


def test_schema_export_preserves_fields_and_binary_metadata():
    schema = pa.schema([
        pa.field("x", pa.int64(), metadata={b"unit": b"a\x00\xff"}),
        pa.field("flag", pa.bool_(), nullable=False),
        pa.field("items", pa.list_(pa.struct([pa.field("y", pa.string(), nullable=False)]))),
    ], metadata=[(b"source", b"\xff\x00"), (b"source", b"second")])
    with make_runtime() as runtime, qe.Session(runtime) as session:
        native = session.from_arrow(schema.empty_table()).schema
    # The snapshot and its exports outlive the session.
    assert pa.schema(native).equals(schema, check_metadata=True)
    assert pa.schema(native).equals(schema, check_metadata=True)
    assert pa.field(native.fields[0]).equals(schema.field("x"), check_metadata=True)


def test_query_schema_export_does_not_pull_the_stream():
    pulls = []

    def batches():
        pulls.append("pull")
        yield pa.record_batch({"x": [1, None, 3]})

    reader = pa.RecordBatchReader.from_batches(pa.schema([("x", pa.int64())]), batches())
    with make_runtime(cpu_threads=1) as runtime, qe.Session(runtime) as session:
        query = session.from_arrow(reader).select((qe.col("x") + 1).alias("value"))
        exported = pa.schema(query.schema)
        assert pulls == []
        assert pa.table(query.collect()).schema.equals(exported)


def test_schema_capsule_outlives_its_owner_and_may_be_dropped():
    field = qe.Field("x", qe.Type.list_(qe.Type.utf8))
    capsule = field.__arrow_c_schema__()
    unused = field.__arrow_c_schema__()
    del field, unused
    gc.collect()
    assert pa.Field._import_from_c_capsule(capsule).name == "x"


def test_name_containing_nul_is_rejected():
    with pytest.raises(ValueError, match="NUL"):
        qe.Field("a\0b", qe.Type.int64).__arrow_c_schema__()
