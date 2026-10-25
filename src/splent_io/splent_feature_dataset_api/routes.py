from flask import render_template
from splent_io.splent_feature_dataset_api import dataset_api_bp


@dataset_api_bp.route("/dataset_api", methods=["GET"])
def index():
    return render_template("dataset_api/index.html")
