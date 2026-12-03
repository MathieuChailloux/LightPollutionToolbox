# -*- coding: utf-8 -*-
"""
/***************************************************************************
 LightPollutionToolbox
                                 A QGIS plugin
 Light pollution indicators (focus on public lighting)
                              -------------------
        begin                : 2023-04-20
        copyright            : (C) 2023 by Antoine Sensier
        email                : antoine.sensier@inrae.fr
 ***************************************************************************/

/***************************************************************************
 *                                                                         *
 *   This program is free software; you can redistribute it and/or modify  *
 *   it under the terms of the GNU General Public License as published by  *
 *   the Free Software Foundation; either version 2 of the License, or     *
 *   (at your option) any later version.                                   *
 *                                                                         *
 ***************************************************************************/
"""
import threading
from functools import partial
from os import path

from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtWidgets import QFileDialog
from qgis.core import (
    QgsApplication,
    QgsProject,
    QgsMapLayer,
    QgsProcessing,
    QgsProcessingAlgRunnerTask,
    QgsProcessingFeedback,
    QgsProcessingParameterEnum,
    QgsVectorFileWriter,
    QgsMapLayerProxyModel
)

from ..qgis_lib import utils, qgsUtils, styles
from ..algs.LightPollutionToolbox_provider import (
    StatisticsRadianceGrid,
    StatisticsBlueEmissionGrid,
    CalculMNS,
    LightPointsViewshed,
    AnalyseVisibilityLightSources
)
from ..algs.radiance_to_points import RadianceToPoints

class BufferedFeedback(QgsProcessingFeedback):
    """Feedback utilisable depuis un thread de tache : il ne touche pas a l'interface.

    Les messages sont gardes en memoire, puis rejoues sur un autre feedback
    (celui de l'interface) avec flush(), depuis le thread principal.
    """

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self._messages = []

    def _add(self, method, message):
        with self._lock:
            self._messages.append((method, message))

    def pushInfo(self, info):
        self._add("pushInfo", info)

    def pushWarning(self, warning):
        self._add("pushWarning", warning)

    def pushDebugInfo(self, info):
        self._add("pushDebugInfo", info)

    def pushCommandInfo(self, info):
        self._add("pushCommandInfo", info)

    def pushConsoleInfo(self, info):
        self._add("pushConsoleInfo", info)

    def reportError(self, error, fatalError=False):
        # GDAL ecrit ses avertissements sur stderr : Processing les transmet comme des erreurs
        if str(error).lstrip().startswith("Warning"):
            self._add("pushWarning", error)
        else:
            self._add("reportError", error)

    def clearMessages(self):
        with self._lock:
            self._messages = []

    def flush(self, target):
        """Rejoue les messages recus sur `target` puis vide le tampon (thread principal uniquement)."""
        with self._lock:
            messages, self._messages = self._messages, []
        for method, message in messages:
            try:
                getattr(target, method)(message)
            except Exception:
                # Le feedback de l'interface peut lever une exception sur reportError :
                # on garde le message dans le journal sans interrompre la suite du traitement
                try:
                    target.pushWarning(str(message))
                except Exception:
                    pass


class ControllerConnector():

    IND_FIELD_POL = 'indice_pol'
    CLASS_BOUNDS_IND_POL = [0,1,2,3,4,5]
    
    RADIANCE = 'Radiance'
    BLUE_EMISSION = 'BlueEmission'
    NB_LIGHT_SOURCES = 'NbLightSources'
    MNS = 'Mns'
    VIEWSHED = 'Viewshed'
    LIGHT_POINTS = 'LightPoints'
    # suffixe des widgets de l'onglet 'Medium resolution visibility'
    SUFFIX_MR = '_MR'
    # Type d'entree du viewshed par onglet (index dans LightPointsViewshed.INPUT_TYPES)
    INPUT_TYPE_HIGH_RES = 0
    INPUT_TYPE_MEDIUM_RES = 1
    
    def __init__(self,dlg):
        self.dlg = dlg
        self.dlg.progressBar.setValue(0)
        
        # Feedback utilise par les taches (thread secondaire) : les messages sont affiches a la fin
        self.taskFeedback = BufferedFeedback()
        self.taskFeedback.progressChanged.connect(self.onTaskProgress)
        
        self.dlg.pushCancelButton.clicked.connect(self.onCancelClicked)
        
        # init Radiance interface
        self.dlg.outFileVectorRadiance.setFilter("*.shp;;*.gpkg")
        self.dlg.outFileRasterRadiance.setFilter("*.tif")
        self.dlg.pushRunRadianceButton.clicked.connect(self.onPbRunRadianceClicked)
        self.dlg.extentFileRadiance.clicked.connect(partial(self.select_file, "vector", self.dlg.mMapLayerComboBoxExtentRadiance))
        self.dlg.imageFileRadiance.clicked.connect(partial(self.select_file, "raster", self.dlg.mMapLayerComboBoxImageRadiance))
        self.dlg.mMapLayerComboBoxExtentRadiance.setFilters(QgsMapLayerProxyModel.Filter.PolygonLayer)
        self.dlg.mMapLayerComboBoxImageRadiance.setFilters(QgsMapLayerProxyModel.Filter.RasterLayer)
        
        self.dlg.mMapLayerComboBoxImageRadiance.layerChanged.connect(self.changeImageInputRadiance)
        
        self.dlg.radioButtonImportGridRadiance.clicked.connect(partial(self.onRbImportCreateClicked, self.dlg.radioButtonImportGridRadiance, self.dlg.stackedGridImportCreateRadiance, self.dlg.widgetImportGridRadiance))
        self.dlg.radioButtonCreateGridRadiance.clicked.connect(partial(self.onRbImportCreateClicked, self.dlg.radioButtonCreateGridRadiance, self.dlg.stackedGridImportCreateRadiance, self.dlg.widgetCreateGridRadiance))
        self.dlg.radioButtonImportGridRadiance.click()
        self.changeImageInputRadiance()
        
        # init Blue emission interface
        self.dlg.outFileVectorBlue.setFilter("*.shp;;*.gpkg")
        self.dlg.pushRunBlueEmissionButton.clicked.connect(self.onPbRunBlueEmissionClicked)
        self.dlg.extentFileBlue.clicked.connect(partial(self.select_file, "vector", self.dlg.mMapLayerComboBoxExtentBlue))
        self.dlg.imageFileBlue.clicked.connect(partial(self.select_file, "raster", self.dlg.mMapLayerComboBoxImageBlue))
        self.dlg.mMapLayerComboBoxExtentBlue.setFilters(QgsMapLayerProxyModel.Filter.PolygonLayer)
        self.dlg.mMapLayerComboBoxImageBlue.setFilters(QgsMapLayerProxyModel.Filter.RasterLayer)
        self.dlg.radioButtonImportGridBlue.clicked.connect(partial(self.onRbImportCreateClicked, self.dlg.radioButtonImportGridBlue, self.dlg.stackedGridImportCreateBlue, self.dlg.widgetImportGridBlue))
        self.dlg.radioButtonCreateGridBlue.clicked.connect(partial(self.onRbImportCreateClicked, self.dlg.radioButtonCreateGridBlue, self.dlg.stackedGridImportCreateBlue, self.dlg.widgetCreateGridBlue))
        self.dlg.radioButtonImportGridBlue.click()
        
        # init calcul MNS
        self.dlg.outputRasterMNS.setFilter("*.tif")
        self.dlg.outputRasterBatiVege.setFilter("*.tif")
        self.dlg.pushRunMNS.clicked.connect(self.onPbRunMNSClicked)
        self.dlg.extentFileMNS.clicked.connect(partial(self.select_file, "vector", self.dlg.mMapLayerComboBoxExtentMNS))
        self.dlg.mntFile.clicked.connect(partial(self.select_file, "raster", self.dlg.mMapLayerComboBoxMNT))
        self.dlg.buildingsFile.clicked.connect(partial(self.select_file, "vector", self.dlg.mMapLayerComboBoxBuildings))
        self.dlg.vegetationFile.clicked.connect(partial(self.select_file, "vector", self.dlg.mMapLayerComboBoxVegetation))
        self.dlg.mMapLayerComboBoxExtentMNS.setFilters(QgsMapLayerProxyModel.Filter.PolygonLayer)
        self.dlg.mMapLayerComboBoxMNT.setFilters(QgsMapLayerProxyModel.Filter.RasterLayer)
        self.dlg.mMapLayerComboBoxBuildings.setFilters(QgsMapLayerProxyModel.Filter.PolygonLayer)
        self.dlg.mMapLayerComboBoxVegetation.setFilters(QgsMapLayerProxyModel.Filter.PolygonLayer)
        self.dlg.mMapLayerComboBoxBuildings.layerChanged.connect(partial(self.setInLayerFromCombo, self.dlg.mMapLayerComboBoxBuildings, self.dlg.mFieldComboBoxBuildings, defaultField="HAUTEUR"))
        self.dlg.mMapLayerComboBoxVegetation.layerChanged.connect(partial(self.setInLayerFromCombo, self.dlg.mMapLayerComboBoxVegetation, self.dlg.mFieldComboBoxVegetation, defaultField="HAUTEUR"))
        # Update pour initialiser les valeurs des champs
        self.setInLayerFromCombo(self.dlg.mMapLayerComboBoxBuildings, self.dlg.mFieldComboBoxBuildings, defaultField="HAUTEUR")
        self.setInLayerFromCombo(self.dlg.mMapLayerComboBoxVegetation, self.dlg.mFieldComboBoxVegetation, defaultField="HAUTEUR")
        
        # init calcul Viewshed
        for suffix in ("", self.SUFFIX_MR):
            self._w("outputRasterViewshed", suffix).setFilter("*.tif")
            self._w("pushRunViewshed", suffix).clicked.connect(partial(self.onPbRunViewshedClicked, suffix))
            self._w("extentFileViewshed", suffix).clicked.connect(partial(self.select_file, "vector", self._w("mMapLayerComboBoxExtentViewshed", suffix)))
            self._w("lightPointsFile", suffix).clicked.connect(partial(self.select_file, "vector", self._w("mMapLayerComboBoxLightPoints", suffix)))
            self._w("rasterFileMNS", suffix).clicked.connect(partial(self.select_file, "raster", self._w("mMapLayerComboBoxMNS", suffix)))
            if suffix != self.SUFFIX_MR:  # pas de raster bati/vegetation dans l'onglet Medium resolution
                self._w("rasterBatiVegeFileViewshed", suffix).clicked.connect(partial(self.select_file, "raster", self._w("mMapLayerComboBoxRasterBatiVegeViewshed", suffix)))
            self._w("mMapLayerComboBoxExtentViewshed", suffix).setFilters(QgsMapLayerProxyModel.Filter.PolygonLayer)
            self._w("mMapLayerComboBoxLightPoints", suffix).setFilters(QgsMapLayerProxyModel.Filter.PointLayer)
            self._w("mMapLayerComboBoxMNS", suffix).setFilters(QgsMapLayerProxyModel.Filter.RasterLayer)
            if suffix != self.SUFFIX_MR:
                self._w("mMapLayerComboBoxRasterBatiVegeViewshed", suffix).setFilters(QgsMapLayerProxyModel.Filter.RasterLayer)
            self._w("mMapLayerComboBoxLightPoints", suffix).layerChanged.connect(partial(self.setInLayerFromCombo, self._w("mMapLayerComboBoxLightPoints", suffix), self._w("mFieldComboBoxLightSource", suffix), defaultField=None))
            self._w("mMapLayerComboBoxLightPoints", suffix).layerChanged.connect(partial(self.setInLayerFromCombo, self._w("mMapLayerComboBoxLightPoints", suffix), self._w("mFieldComboBoxRadius", suffix), defaultField=None))
            # Update pour initialiser les valeurs des champs
            self.setInLayerFromCombo(self._w("mMapLayerComboBoxLightPoints", suffix), self._w("mFieldComboBoxLightSource", suffix), defaultField=None)
            self.setInLayerFromCombo(self._w("mMapLayerComboBoxLightPoints", suffix), self._w("mFieldComboBoxRadius", suffix), defaultField=None)
        
        
        # init Number of light visibility
        for suffix in ("", self.SUFFIX_MR):
            self._w("outputFileNbLight", suffix).setFilter("*.shp;;*.gpkg")
            if suffix != self.SUFFIX_MR:  # pas de sortie raster en Medium resolution
                self._w("outputRasterFileNbLight", suffix).setFilter("*.tif")
            self._w("pushRunNbLightButton", suffix).clicked.connect(partial(self.onPbRunNbLightClicked, suffix))
            self._w("extentFileNbLight", suffix).clicked.connect(partial(self.select_file, "vector", self._w("mMapLayerComboBoxExtentNbLight", suffix)))
            self._w("viewshedFile", suffix).clicked.connect(partial(self.select_file, "raster", self._w("mMapLayerComboBoxViewshedResult", suffix)))
            if suffix != self.SUFFIX_MR:  # pas de raster bati/vegetation en Medium resolution
                self._w("rasterBatiVegeFile", suffix).clicked.connect(partial(self.select_file, "raster", self._w("mMapLayerComboBoxRasterBatiVege", suffix)))
            self._w("mMapLayerComboBoxExtentNbLight", suffix).setFilters(QgsMapLayerProxyModel.Filter.PolygonLayer)
            self._w("mMapLayerComboBoxViewshedResult", suffix).setFilters(QgsMapLayerProxyModel.Filter.RasterLayer)
            if suffix != self.SUFFIX_MR:
                self._w("mMapLayerComboBoxRasterBatiVege", suffix).setFilters(QgsMapLayerProxyModel.Filter.RasterLayer)
            self._w("radioButtonImportGridNbLight", suffix).clicked.connect(partial(self.onRbImportCreateClicked, self._w("radioButtonImportGridNbLight", suffix), self._w("stackedGridImportCreateNbLight", suffix), self._w("widgetImportGridNbLight", suffix)))
            self._w("radioButtonCreateGridNbLight", suffix).clicked.connect(partial(self.onRbImportCreateClicked, self._w("radioButtonCreateGridNbLight", suffix), self._w("stackedGridImportCreateNbLight", suffix), self._w("widgetCreateGridNbLight", suffix)))
            self._w("radioButtonImportGridNbLight", suffix).click()
        
        
        # init Light points extraction (Medium resolution visibility)
        self.dlg.outputLightPoints_MR.setFilter("*.shp;;*.gpkg")
        self.dlg.pushRunMNS_MR.clicked.connect(self.onPbRunLightPointsClicked)
        self.dlg.extentFileMNS_MR.clicked.connect(partial(self.select_file, "vector", self.dlg.mMapLayerComboBoxExtentMNS_MR))
        self.dlg.inputRasterFile_MR.clicked.connect(partial(self.select_file, "raster", self.dlg.mMapLayerComboBoxInputRaster_MR))
        self.dlg.mMapLayerComboBoxExtentMNS_MR.setFilters(QgsMapLayerProxyModel.Filter.PolygonLayer)
        self.dlg.mMapLayerComboBoxInputRaster_MR.setFilters(QgsMapLayerProxyModel.Filter.RasterLayer)
        
        self.task = None
        self.taskRun = False  
        
    # def initGui(self):
        # self.activateGroupDisplay()
    
        
    def onPbRunRadianceClicked(self):
        self.togglePushButton(False)
        self.dlg.context.setFeedback(self.taskFeedback)
        
        out_path_vector = QgsProcessing.TEMPORARY_OUTPUT
        if self.dlg.outFileVectorRadiance.filePath():
            out_path_vector = self.dlg.outFileVectorRadiance.filePath()
        out_path_raster = QgsProcessing.TEMPORARY_OUTPUT
        if self.dlg.outFileRasterRadiance.filePath():
            out_path_raster = self.dlg.outFileRasterRadiance.filePath()
            
        in_extent_zone = self.dlg.mMapLayerComboBoxExtentRadiance.currentLayer()
        in_raster = self.dlg.mMapLayerComboBoxImageRadiance.currentLayer()
        grid_size = self.dlg.gridSizeRadiance.value()
        type_grid = self.dlg.gridTypeRadiance.currentIndex()
        if self.dlg.radioButtonImportGridRadiance.isChecked():
            in_grid = self.dlg.gridFileRadiance.filePath()
            if not in_grid :
                self.dlg.radioButtonCreateGridRadiance.click()
        else:
            in_grid = None           
        
        red_band = self.dlg.doubleSpinBox_redband_radiance.value()
        green_band = self.dlg.doubleSpinBox_greenband_radiance.value()
        blue_band = self.dlg.doubleSpinBox_blueband_radiance.value()
        
        self.testRemoveLayer(out_path_vector)
        self.testRemoveLayer(out_path_raster)
        self.taskRun = True
        parameters = { StatisticsRadianceGrid.EXTENT_ZONE : in_extent_zone,
                       StatisticsRadianceGrid.RASTER_INPUT : in_raster,
                       StatisticsRadianceGrid.GRID_LAYER_INPUT : in_grid,
                       StatisticsRadianceGrid.DIM_GRID: grid_size,
                       StatisticsRadianceGrid.TYPE_GRID: type_grid,
                       StatisticsRadianceGrid.RED_BAND_INPUT:red_band,
                       StatisticsRadianceGrid.GREEN_BAND_INPUT:green_band,
                       StatisticsRadianceGrid.BLUE_BAND_INPUT:blue_band,
                       StatisticsRadianceGrid.OUTPUT_STAT : out_path_vector,
                       StatisticsRadianceGrid.OUTPUT_RASTER_RADIANCE : out_path_raster}
        
        alg = QgsApplication.processingRegistry().algorithmById("LPT:StatisticsRadianceGrid")
        self.logAlgorithmParameters(alg, parameters)
        self.task = QgsProcessingAlgRunnerTask(alg, parameters, self.dlg.context, self.taskFeedback)
        self.task.executed.connect(partial(self.task_finished, self.dlg.context, self.RADIANCE))
        QgsApplication.taskManager().addTask(self.task)

    
    def onPbRunBlueEmissionClicked(self):
        self.togglePushButton(False)
        self.dlg.context.setFeedback(self.taskFeedback)
        
        out_path_vector = QgsProcessing.TEMPORARY_OUTPUT
        if self.dlg.outFileVectorBlue.filePath():
            out_path_vector = self.dlg.outFileVectorBlue.filePath()
            
        in_extent_zone = self.dlg.mMapLayerComboBoxExtentBlue.currentLayer()
        in_raster = self.dlg.mMapLayerComboBoxImageBlue.currentLayer()

        grid_size = self.dlg.gridSizeBlue.value()
        type_grid = self.dlg.gridTypeBlue.currentIndex()
        if self.dlg.radioButtonImportGridBlue.isChecked():
            in_grid = self.dlg.gridFileBlue.filePath()
            if not in_grid :
                self.dlg.radioButtonCreateGridBlue.click()
        else:
            in_grid = None
        
        red_band = self.dlg.doubleSpinBox_redband_blue.value()
        green_band = self.dlg.doubleSpinBox_greenband_blue.value()
        blue_band = self.dlg.doubleSpinBox_blueband_blue.value()
        
        self.testRemoveLayer(out_path_vector)
        self.taskRun = True
        parameters = { StatisticsBlueEmissionGrid.EXTENT_ZONE : in_extent_zone,
                       StatisticsBlueEmissionGrid.RASTER_INPUT : in_raster,
                       StatisticsBlueEmissionGrid.GRID_LAYER_INPUT : in_grid,
                       StatisticsBlueEmissionGrid.DIM_GRID_CALC: grid_size,
                       StatisticsBlueEmissionGrid.TYPE_GRID: type_grid,
                       StatisticsBlueEmissionGrid.RED_BAND_INPUT:red_band,
                       StatisticsBlueEmissionGrid.GREEN_BAND_INPUT:green_band,
                       StatisticsBlueEmissionGrid.BLUE_BAND_INPUT:blue_band,
                       StatisticsBlueEmissionGrid.OUTPUT_STAT_CALC : out_path_vector}
        
        alg = QgsApplication.processingRegistry().algorithmById("LPT:StatisticsBlueEmissionGrid")
        self.logAlgorithmParameters(alg, parameters)
        self.task = QgsProcessingAlgRunnerTask(alg, parameters, self.dlg.context, self.taskFeedback)
        self.task.executed.connect(partial(self.task_finished, self.dlg.context, self.BLUE_EMISSION))
        QgsApplication.taskManager().addTask(self.task)


    def onPbRunMNSClicked(self):
        self.togglePushButton(False)
        self.dlg.context.setFeedback(self.taskFeedback)
        
        out_path_raster_MNS = QgsProcessing.TEMPORARY_OUTPUT
        if self.dlg.outputRasterMNS.filePath():
            out_path_raster_MNS = self.dlg.outputRasterMNS.filePath()
        out_path_raster_bati_vege = QgsProcessing.TEMPORARY_OUTPUT
        if self.dlg.outputRasterBatiVege.filePath():
            out_path_raster_bati_vege = self.dlg.outputRasterBatiVege.filePath()    

        in_extent_zone = self.dlg.mMapLayerComboBoxExtentMNS.currentLayer()
        in_raster_mnt = self.dlg.mMapLayerComboBoxMNT.currentLayer()
        
        buffer_radius = self.dlg.RadiusMNSValue.value()
        in_buildings = self.dlg.mMapLayerComboBoxBuildings.currentLayer()
        heigt_builings_field = self.dlg.mFieldComboBoxBuildings.currentField()
        in_vegetation = self.dlg.mMapLayerComboBoxVegetation.currentLayer()
        heigt_vegetation_field = self.dlg.mFieldComboBoxVegetation.currentField()
        default_height_vegetation = self.dlg.vegetationHeightValue.value()
        
        self.testRemoveLayer(out_path_raster_MNS)
        self.testRemoveLayer(out_path_raster_bati_vege)
        self.taskRun = True
        parameters = { CalculMNS.EXTENT_ZONE : in_extent_zone,
                       CalculMNS.RASTER_MNT_INPUT : in_raster_mnt,
                       CalculMNS.BATI_INPUT : in_buildings,
                       CalculMNS.BUFFER_RADIUS : buffer_radius,
                       CalculMNS.HEIGHT_FIELD_BATI : heigt_builings_field,
                       CalculMNS.VEGETATION_INPUT : in_vegetation,
                       CalculMNS.HEIGHT_FIELD_VEGETATION : heigt_vegetation_field,
                       CalculMNS.DEFAULT_HEIGHT_VEGETATION : default_height_vegetation,
                       CalculMNS.OUTPUT_RASTER_MNS : out_path_raster_MNS,
                       CalculMNS.OUTPUT_RASTER_BATI : out_path_raster_bati_vege}
        
        alg = QgsApplication.processingRegistry().algorithmById("LPT:CalculMNS")
        self.logAlgorithmParameters(alg, parameters)
        self.task = QgsProcessingAlgRunnerTask(alg, parameters, self.dlg.context, self.taskFeedback)
        self.task.executed.connect(partial(self.task_finished, self.dlg.context, self.MNS))
        QgsApplication.taskManager().addTask(self.task)
        
   
    def onPbRunViewshedClicked(self, suffix):
        self.togglePushButton(False)
        self.dlg.context.setFeedback(self.taskFeedback)
        
        out_path_raster_viewshed = QgsProcessing.TEMPORARY_OUTPUT
        if self._w("outputRasterViewshed", suffix).filePath():
            out_path_raster_viewshed = self._w("outputRasterViewshed", suffix).filePath() 

        in_extent_zone = self._w("mMapLayerComboBoxExtentViewshed", suffix).currentLayer()
        in_light_points = self._w("mMapLayerComboBoxLightPoints", suffix).currentLayer()
        in_raster_mns = self._w("mMapLayerComboBoxMNS", suffix).currentLayer()
        # pas de raster bati/vegetation dans l'onglet Medium resolution visibility
        in_raster_bati_vege = None
        if suffix != self.SUFFIX_MR:
            in_raster_bati_vege = self._w("mMapLayerComboBoxRasterBatiVegeViewshed", suffix).currentLayer()
        
        height_observer_value = self._w("observerHeightValue", suffix).value()
        height_light_source_field = self._w("mFieldComboBoxLightSource", suffix).currentField()
        height_light_source_value = self._w("lightSourceHeightValue", suffix).value()
        height_radius_field = self._w("mFieldComboBoxRadius", suffix).currentField()
        height_radius_value = self._w("radiusViewshedValue", suffix).value()
        # Type d'entree fixe selon l'onglet (index dans LightPointsViewshed.INPUT_TYPES)
        input_type = self.INPUT_TYPE_MEDIUM_RES if suffix == self.SUFFIX_MR else self.INPUT_TYPE_HIGH_RES
        self.viewshedInputType = input_type  # utilise pour choisir le style dans task_finished
        
        self.testRemoveLayer(out_path_raster_viewshed)
        
        self.taskRun = True
        parameters = { LightPointsViewshed.EXTENT_ZONE : in_extent_zone,
                       LightPointsViewshed.LIGHT_PTS_INPUT : in_light_points,
                       LightPointsViewshed.INPUT_TYPE : input_type,
                       LightPointsViewshed.OBSERVER_HEIGHT : height_observer_value,
                       LightPointsViewshed.LIGHT_SOURCE_HEIGHT_FIELD : height_light_source_field,
                       LightPointsViewshed.LIGHT_SOURCE_HEIGHT : height_light_source_value,
                       LightPointsViewshed.RADIUS_ANALYSIS_FIELD : height_radius_field,
                       LightPointsViewshed.RADIUS_ANALYSIS : height_radius_value,
                       LightPointsViewshed.RASTER_BATI_INPUT : in_raster_bati_vege,
                       LightPointsViewshed.DEM : in_raster_mns,
                       LightPointsViewshed.USE_CURVATURE : False,
                       LightPointsViewshed.ANALYSIS_TYPE : 0,
                       LightPointsViewshed.REFRACTION : 0.13,
                       LightPointsViewshed.OPERATOR :0,
                       LightPointsViewshed.OUTPUT : out_path_raster_viewshed}
        
        alg = QgsApplication.processingRegistry().algorithmById("LPT:LightPointsViewshed")
        self.logAlgorithmParameters(alg, parameters)
        self.task = QgsProcessingAlgRunnerTask(alg, parameters, self.dlg.context, self.taskFeedback)
        self.task.executed.connect(partial(self.task_finished, self.dlg.context, self.VIEWSHED))
        QgsApplication.taskManager().addTask(self.task)
    
    def onPbRunNbLightClicked(self, suffix):
        self.togglePushButton(False)
        self.dlg.context.setFeedback(self.taskFeedback)
        
        out_path_vector = QgsProcessing.TEMPORARY_OUTPUT
        if self._w("outputFileNbLight", suffix).filePath():
            out_path_vector = self._w("outputFileNbLight", suffix).filePath()
            
        in_extent_zone = self._w("mMapLayerComboBoxExtentNbLight", suffix).currentLayer()
        in_raster_viewshed = self._w("mMapLayerComboBoxViewshedResult", suffix).currentLayer()
        # pas de raster bati/vegetation dans l'onglet Medium resolution visibility
        in_raster_bati_vege = None
        if suffix != self.SUFFIX_MR:
            in_raster_bati_vege = self._w("mMapLayerComboBoxRasterBatiVege", suffix).currentLayer()
        # Type d'entree du viewshed fixe selon l'onglet (index dans LightPointsViewshed.INPUT_TYPES)
        input_type = self.INPUT_TYPE_MEDIUM_RES if suffix == self.SUFFIX_MR else self.INPUT_TYPE_HIGH_RES
        self.nbLightInputType = input_type  # utilise pour choisir le style dans task_finished
        grid_size = self._w("gridSizeNbLight", suffix).value()
        type_grid = self._w("gridTypeNbLight", suffix).currentIndex()
        if self._w("radioButtonImportGridNbLight", suffix).isChecked():
            in_grid = self._w("gridFileNbLight", suffix).filePath()
            if not in_grid :
                self._w("radioButtonCreateGridNbLight", suffix).click()
        else:
            in_grid = None
        
        self.testRemoveLayer(out_path_vector)
        self.taskRun = True
        parameters = { AnalyseVisibilityLightSources.EXTENT_ZONE : in_extent_zone,
                       AnalyseVisibilityLightSources.VIEWSHED_INPUT : in_raster_viewshed,
                       AnalyseVisibilityLightSources.RASTER_BATI_INPUT : in_raster_bati_vege,
                       AnalyseVisibilityLightSources.GRID_LAYER_INPUT : in_grid,
                       AnalyseVisibilityLightSources.DIM_GRID: grid_size,
                       AnalyseVisibilityLightSources.TYPE_GRID: type_grid,
                       AnalyseVisibilityLightSources.INPUT_TYPE: input_type,
                       AnalyseVisibilityLightSources.OUTPUT_NB_SRC_VIS: out_path_vector}
        
        # Hauteur max observateur et sortie raster : uniquement en haute resolution (avec raster bati/vegetation)
        if suffix != self.SUFFIX_MR:
            out_path_raster = QgsProcessing.TEMPORARY_OUTPUT
            if self._w("outputRasterFileNbLight", suffix).filePath():
                out_path_raster = self._w("outputRasterFileNbLight", suffix).filePath()
            parameters[AnalyseVisibilityLightSources.MASK_HEIGHT] = self._w("maskHeightValue", suffix).value()
            parameters[AnalyseVisibilityLightSources.OUTPUT_NB_SRC_RASTER] = out_path_raster
        
        alg = QgsApplication.processingRegistry().algorithmById("LPT:AnalyseVisibilityLightSources")
        self.logAlgorithmParameters(alg, parameters)
        self.task = QgsProcessingAlgRunnerTask(alg, parameters, self.dlg.context, self.taskFeedback)
        self.task.executed.connect(partial(self.task_finished, self.dlg.context, self.NB_LIGHT_SOURCES))
        QgsApplication.taskManager().addTask(self.task)
   
   
    def onPbRunLightPointsClicked(self):
        self.togglePushButton(False)
        self.dlg.context.setFeedback(self.taskFeedback)
        
        out_path_vector = QgsProcessing.TEMPORARY_OUTPUT
        if self.dlg.outputLightPoints_MR.filePath():
            out_path_vector = self.dlg.outputLightPoints_MR.filePath()
        
        in_extent_zone = self.dlg.mMapLayerComboBoxExtentMNS_MR.currentLayer()
        in_raster = self.dlg.mMapLayerComboBoxInputRaster_MR.currentLayer()
        threshold = self.dlg.thresholdValue_MR.value()
        
        self.testRemoveLayer(out_path_vector)
        self.taskRun = True
        parameters = { RadianceToPoints.EXTENT_ZONE : in_extent_zone,
                       RadianceToPoints.RASTER_INPUT : in_raster,
                       RadianceToPoints.THRESHOLD : threshold,
                       RadianceToPoints.OUTPUT_VECTOR : out_path_vector}
        
        alg = QgsApplication.processingRegistry().algorithmById("LPT:RadianceToPoints")
        self.logAlgorithmParameters(alg, parameters)
        self.task = QgsProcessingAlgRunnerTask(alg, parameters, self.dlg.context, self.taskFeedback)
        self.task.executed.connect(partial(self.task_finished, self.dlg.context, self.LIGHT_POINTS))
        QgsApplication.taskManager().addTask(self.task)
   
   
    def tr(self, string):
        """Traduit `string` dans le contexte ControllerConnector (extrait par pylupdate)."""
        return QCoreApplication.translate("ControllerConnector", string)


    def _w(self, name, suffix=""):
        """Retourne le widget `name` de l'onglet standard (suffix="") ou de l'onglet 'Medium resolution visibility' (suffix="_MR")."""
        return getattr(self.dlg, name + suffix)
    
    
    def onRbImportCreateClicked(self, radioButton, stackedGrid, widgetGrid):
        if radioButton.isChecked():
            stackedGrid.setCurrentWidget(widgetGrid)

    
    def applyQmlStyle(self, layer, qml_name):
        """Applique un style QML du dossier assets du plugin sur une couche du projet.

        Le style applique dans postProcessAlgorithm concerne une autre instance de la couche
        (chargee dans le contexte) et n'est pas enregistre : il faut donc l'appliquer ici.
        """
        qml_path = path.join(path.dirname(path.dirname(__file__)), 'assets', qml_name)
        msg, ok = layer.loadNamedStyle(qml_path)
        if not ok:
            self.dlg.feedback.pushWarning("Could not apply style %s: %s" % (qml_path, msg))
        layer.triggerRepaint()
        layer.emitStyleChanged()  # rafraichit la legende
    
    
    def onTaskProgress(self, progress):
        """Transmet la progression de la tache a l'interface (appele dans le thread principal)."""
        self.dlg.feedback.setProgress(progress)
    
    
    def onCancelClicked(self):
        if self.taskRun:
            self.task.cancel()
            # self.taskRun = False           
        else:
            self.togglePushButton(True)
            self.dlg.close()
         
    
    def formatParameterValue(self, definition, value):
        """Texte lisible d'une valeur de parametre pour le journal."""
        if value is None:
            return "(none)"
        if isinstance(value, QgsMapLayer):
            return "%s [%s]" % (value.name(), value.source())
        if isinstance(definition, QgsProcessingParameterEnum) and isinstance(value, int):
            options = definition.options()
            if 0 <= value < len(options):
                return "%s (%s)" % (value, options[value])
        return str(value)
    
    
    def logAlgorithmParameters(self, alg, parameters):
        """Ecrit dans le journal l'algorithme appele et les parametres utilises."""
        feedback = self.dlg.feedback
        feedback.pushInfo("")
        feedback.pushInfo("=== %s (%s) ===" % (alg.displayName(), alg.id()))
        for definition in alg.parameterDefinitions():
            name = definition.name()
            if name in parameters:
                text = self.formatParameterValue(definition, parameters[name])
            else:
                text = "%s (default)" % self.formatParameterValue(definition, definition.defaultValue())
            feedback.pushInfo("%s [%s] : %s" % (definition.description(), name, text))
    
    
    def testRemoveLayer(self, layer_path):
        # Remove layer if existe
        # List existing layers ids
        existing_layers_ids = [layer.id() for layer in QgsProject.instance().mapLayers().values()]
        # List existing layers paths
        existing_layers_paths = [layer.dataProvider().dataSourceUri().split('|')[0] for layer in QgsProject.instance().mapLayers().values()]

        if layer_path in existing_layers_paths:
            id_to_remove = existing_layers_ids[existing_layers_paths.index(layer_path)]
            QgsProject.instance().removeMapLayer(id_to_remove)
            if layer_path.endswith(".shp"):
                QgsVectorFileWriter.deleteShapeFile(layer_path)
            
            
    def select_file(self, fileType, mapLayerComboBox):
        qfd = QFileDialog()
        # TODO : pylupdate range les chaines self.dlg.tr(...) dans un contexte 'self.dlg' qui ne correspond
        # pas au contexte d'execution : elles ne sont jamais traduites, utiliser self.tr(...)
        if fileType == "raster":
            filt = self.dlg.tr("Raster files(*.tif)")
        elif fileType == "vector":
            filt = self.dlg.tr("(*.shp);;(*.gpkg)")
            
        title = self.dlg.tr("Select a "+fileType+" file")
        f, _ = QFileDialog.getOpenFileName(qfd, title, ".", filt)
        if f != "" and f is not None:
            if fileType == "raster":
                layer = qgsUtils.loadRasterLayer(f)
            elif fileType == "vector":
                layer = qgsUtils.loadVectorLayer(f)
            QgsProject.instance().addMapLayer(layer)
            mapLayerComboBox.setLayer(layer)
    
    
    def setInLayerFromCombo(self, comboboxLayer, comboboxField, defaultField):
        utils.debug("setInLayerFromCombo")
        layer = comboboxLayer.currentLayer()
        utils.debug(str(layer.__class__.__name__))
        if layer:
            path = qgsUtils.pathOfLayer(layer)
            comboboxField.setLayer(layer)
            if defaultField:
                if layer.fields().indexOf(defaultField) > 0:
                    comboboxField.setField(defaultField)
        else:
            utils.warn("Could not load selection in layer")
            
     
    def changeImageInputRadiance(self):
        # on cache la sortie raster de radiance et les paramètres avancées de choix des bandes si le raster en entrée a une seule bande
        in_raster = self.dlg.mMapLayerComboBoxImageRadiance.currentLayer()
        if  in_raster and in_raster.bandCount() == 1:
            self.dlg.mGroupBox.hide()
            self.dlg.labelExtentOutputRasterRadiance.hide()
            self.dlg.outFileRasterRadiance.hide()
        else:
            self.dlg.mGroupBox.show()
            self.dlg.labelExtentOutputRasterRadiance.show()
            self.dlg.outFileRasterRadiance.show()
        
     
    def togglePushButton(self, activate):
        if not activate:
            # Debut d'un traitement : on efface l'etat du precedent
            self.dlg.progressBar.setValue(0)
            self.dlg.lblProgress.setText(self.tr("Treatment running..."))
        self.dlg.pushRunRadianceButton.setEnabled(activate)
        self.dlg.pushRunBlueEmissionButton.setEnabled(activate)
        self.dlg.pushRunMNS.setEnabled(activate)
        self.dlg.pushRunViewshed.setEnabled(activate)
        self.dlg.pushRunNbLightButton.setEnabled(activate)
        self.dlg.pushRunMNS_MR.setEnabled(activate)
        self.dlg.pushRunViewshed_MR.setEnabled(activate)
        self.dlg.pushRunNbLightButton_MR.setEnabled(activate)
     
     
    def task_finished(self, context, indicator, successful, results):
        # finally : une erreur au chargement/style des sorties ne doit pas laisser l'interface bloquee
        try:
            # Affiche dans le journal les messages recus pendant l'execution de la tache
            self.taskFeedback.flush(self.dlg.feedback)
            if self.task.isCanceled():
                self.dlg.progressBar.setValue(0)
                self.dlg.lblProgress.setText(self.tr("Treatment canceled"))
                self.dlg.feedback.pushWarning("Treatement canceled")
                self.dlg.tabWidget.setCurrentWidget(self.dlg.tabLog)
            elif bool(results): # elif successful:
                # Certains algorithmes sautent des etapes (ex. sans raster bati) et n'atteignent pas 100%
                self.dlg.progressBar.setValue(100)
                # Sans ce message, une barre a 100% ne distingue pas un traitement termine d'un traitement en cours
                self.dlg.lblProgress.setText(self.tr("Treatment finished"))
                self.dlg.feedback.pushInfo("Treatment finished")
                for outputkey in results.keys():
                    if ".tif" in results[outputkey]:
                        output_layer = qgsUtils.loadRasterLayer(results[outputkey])
                    else:
                        output_layer = qgsUtils.loadVectorLayer(results[outputkey])
                        
                    if output_layer.isValid():
                        QgsProject.instance().addMapLayer(output_layer)
                        
                    if indicator == self.RADIANCE:
                        if ".tif" not in results[outputkey]:
                            # styles.setCustomClassesInd_Pol_Category(output_layer, self.IND_FIELD_POL, self.CLASS_BOUNDS_IND_POL)
                            bounds = styles.getQuantileBounds(output_layer, 'tot_mean', round_decimal=2)
                            styles.setCustomClassesInd_Pol_Graduate(output_layer, 'tot_mean', bounds, round_decimal=2)
                    elif indicator == self.BLUE_EMISSION:
                        if ".tif" not in results[outputkey]:
                            styles.setCustomClassesInd_Pol_Category(output_layer, self.IND_FIELD_POL, self.CLASS_BOUNDS_IND_POL)
                    elif indicator == self.NB_LIGHT_SOURCES:
                        if outputkey == AnalyseVisibilityLightSources.OUTPUT_NB_SRC_RASTER:
                            # Raster du nombre de sources visibles (present si un raster bati/vegetation est fourni) :
                            # meme style que le viewshed en haute resolution (viewshed_sources.qml)
                            if output_layer.isValid():
                                self.applyQmlStyle(output_layer, LightPointsViewshed.INPUT_TYPE_QML[self.INPUT_TYPE_HIGH_RES])
                        elif ".tif" not in results[outputkey] and output_layer.isValid():
                            self.applyQmlStyle(output_layer, AnalyseVisibilityLightSources.INPUT_TYPE_QML[self.nbLightInputType])
                    elif indicator == self.VIEWSHED:
                        # Style applique uniquement dans l'onglet Medium resolution (pas pour la haute resolution)
                        if self.viewshedInputType == self.INPUT_TYPE_MEDIUM_RES and outputkey == LightPointsViewshed.OUTPUT and output_layer.isValid():
                            self.applyQmlStyle(output_layer, LightPointsViewshed.INPUT_TYPE_QML[self.viewshedInputType])
            else: # FAIL
                 self.dlg.lblProgress.setText(self.tr("Treatment failed"))
                 self.dlg.feedback.pushWarning("Treatement failed")
                 self.dlg.tabWidget.setCurrentWidget(self.dlg.tabLog)
        finally:
            self.togglePushButton(True)
            self.task.disconnect()
            self.taskRun = False


