from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models


class Liquidacion(models.Model):
    empleado = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="liquidaciones",
    )
    # El primer día identifica el mes de remuneración.
    periodo = models.DateField()
    monto_liquido = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0"))],
    )

    class Meta:
        ordering = ["-periodo"]
        constraints = [
            models.UniqueConstraint(
                fields=["empleado", "periodo"],
                name="liquidacion_empleado_periodo_unico",
            ),
            models.CheckConstraint(
                condition=models.Q(periodo__day=1),
                name="liquidacion_periodo_primer_dia",
            ),
            models.CheckConstraint(
                condition=models.Q(monto_liquido__gte=0),
                name="liquidacion_monto_no_negativo",
            ),
        ]

    def __str__(self):
        return f"Liquidación {self.periodo:%Y-%m}"
